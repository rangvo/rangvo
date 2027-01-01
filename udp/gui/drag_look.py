"""What is seen under the pointer while things are dragged on a page (30 Dec 2026, the owner's recording: "a square piece of the
page goes along").

Photoshop, Canva and Acrobat show the thing itself and nothing round it, and the place it left already looks as it will
after the drop. Here:

* `Cut` – at once, from what is on the screen: the ink of the dragged things without the paper between it, and paper where
  it was. Good enough for the first moment.
* `group_look()` – as soon as it is worked out in the background (page_objects.lift_group_job): exactly what will be put down.

Both give what the canvas paints: (the picture, where it lies, what the page looks like without it, where that lies)."""
from __future__ import annotations

import numpy as np
import pymupdf as fitz
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap

from .. import page_objects as po
from .. import pdf_edit as pe


def _array(pix: QPixmap):
    img = pix.toImage().convertToFormat(QImage.Format_RGB888)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
    return a.reshape(img.height(), img.width(), 3).copy()


def _pixmap(rgb, alpha=None) -> QPixmap:
    h, w = rgb.shape[:2]
    if alpha is None:
        rgb = np.ascontiguousarray(rgb)
        return QPixmap.fromImage(QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888).copy())
    rgba = np.ascontiguousarray(np.dstack([rgb[:, :, :3], alpha]))
    return QPixmap.fromImage(QImage(rgba.data, w, h, w * 4, QImage.Format_RGBA8888).copy())


def cut_ink(rgb, pieces: list[tuple[int, int, int, int]]):
    """(see-through mask, the picture with paper in its place) of the pieces (boxes in the pixels of `rgb`). None: the pieces
    aren't ink on paper but photos (then their whole boxes are the things)."""
    alpha = np.zeros(rgb.shape[:2], np.uint8)
    rest = rgb.copy()
    H, W = alpha.shape
    any_ink = False
    for x0, y0, x1, y1 in pieces:
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        a = rgb[y0:y1, x0:x1].astype(np.int16)
        light = a.sum(axis=2)
        top = np.percentile(light, 90)
        paper = np.median(a[light >= top - 24], axis=0)
        off = np.abs(a - paper).max(axis=2)
        if (off < 14).mean() < 0.25:                         # (a photo, a filled box: all of it)
            alpha[y0:y1, x0:x1] = 255
        else:
            alpha[y0:y1, x0:x1] = np.maximum(alpha[y0:y1, x0:x1], np.clip((off - 10) * 6, 0, 255).astype(np.uint8))
            any_ink = True
        gone = alpha[y0:y1, x0:x1] > 0
        rest[y0:y1, x0:x1][gone] = paper.astype(np.uint8)
    return (alpha, rest) if any_ink else None


def from_screen(canvas) -> tuple | None:
    """The selection cut out of what the canvas shows right now (a few milliseconds)."""
    if canvas.pix is None or canvas.selected is None:
        return None
    whole = QRect(canvas.pix_at, canvas.pix.size())
    boxes = [canvas.disp(r).toAlignedRect().adjusted(-1, -1, 1, 1).intersected(whole)
             for r in (canvas.pieces or [canvas.selected])]
    area = QRect()
    for b in boxes:
        area = area.united(b)
    if area.width() < 3 or area.height() < 3:
        return None
    at = area.topLeft()
    rgb = _array(canvas.pix.copy(area.translated(-canvas.pix_at)))
    got = cut_ink(rgb, [(b.x() - at.x(), b.y() - at.y(), b.x() - at.x() + b.width(), b.y() - at.y() + b.height()) for b in boxes])
    if got is None:
        return None
    r = QRectF(area)
    a, b = canvas.page_pt(r.topLeft()), canvas.page_pt(r.bottomRight())
    there = fitz.Rect(a, b)
    there.normalize()
    return _pixmap(rgb, got[0]), there, _pixmap(got[1]), there


def _own_pixels(doc, item, layer: str = "SMask") -> QPixmap:
    """A picture's pixels with its see-through layer (as a PNG in between it took four times as long)."""
    info = pe._info(doc, item)
    t = fitz.Matrix(info["transform"]) if info and info.get("transform") else None
    kind, mask = doc.xref_get_key(item.xref, layer)
    if t is not None and t.a > 0 and t.d > 0 and abs(t.b) < 1e-6 and abs(t.c) < 1e-6:
        pix = fitz.Pixmap(doc, item.xref)
        if pix.n - pix.alpha != 3 or pix.alpha:
            pix = fitz.Pixmap(fitz.Pixmap(fitz.csRGB, pix), 0) if pix.alpha else fitz.Pixmap(fitz.csRGB, pix)
        rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3].reshape(pix.height, pix.width, 3)
        if kind != "xref":
            return _pixmap(rgb)
        m = fitz.Pixmap(doc, int(mask.split()[0]))
        if (m.width, m.height, m.n) == (pix.width, pix.height, 1):
            return _pixmap(rgb, np.frombuffer(m.samples, np.uint8).reshape(m.height, m.stride)[:, :m.width])
    own = QPixmap()
    own.loadFromData(pe.image_bytes(doc, item))
    return own


def pictures_look(view, doc, items) -> tuple | None:
    """Pictures of their own (a seal lifted before): their own pixels in the order they lie, and the page without them."""
    if not items or not all(isinstance(i, pe.ImageItem) and i.xref for i in items):
        return None
    canvas = view.canvas
    page = doc[items[0].page]
    if page.rotation:
        return None
    box = fitz.Rect()
    for i in items:
        box |= fitz.Rect(i.rect)
    box &= page.rect
    z = view.zoom_factor()
    m = fitz.Matrix(z, z)
    one = fitz.open()
    try:
        one.insert_pdf(doc, from_page=page.number, to_page=page.number, annots=False, links=False)
        clip = fitz.Rect((box * m).irect) * ~m
        with_it = {tuple(round(v, 1) for v in i.rect) for i in items}
        mine = [i for i in pe.images(one, 0) if tuple(round(v, 1) for v in i.rect) in with_it]
        if len(mine) != len(items):
            return None
        for i in mine:
            pe._remove_one(one, i)
        pix = one[0].get_pixmap(matrix=m, clip=clip, alpha=False)
        rest = QPixmap.fromImage(QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy())
        there = fitz.Rect(pix.irect) * ~m
    finally:
        one.close()
    k = max(z, 1.0)
    pic = QPixmap(max(1, round(box.width * k)), max(1, round(box.height * k)))
    pic.fill(Qt.transparent)
    p = QPainter(pic)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    try:
        for i in po.in_pile(doc, items):
            own = _own_pixels(doc, i)
            if not own.isNull():
                r = fitz.Rect(i.rect)
                p.drawPixmap(QRectF((r.x0 - box.x0) * k, (r.y0 - box.y0) * k, r.width * k, r.height * k), own, QRectF(own.rect()))
    finally:
        p.end()
    canvas.update()
    return pic, box, rest, there


def group_picture(apart, img, to_px) -> tuple | None:
    """(any thread) What a group lifted out of a scan looks like, and what changes on the page: arrays with their see-through
    masks and their boxes in display coordinates."""
    spots = []
    for _it, (own, alpha, where) in apart.things:
        q = where * to_px
        spots.append((round(q.x0), round(q.y0), own, alpha))
    if not spots:
        return None
    x0, y0 = min(s[0] for s in spots), min(s[1] for s in spots)
    x1, y1 = max(s[0] + s[2].shape[1] for s in spots), max(s[1] + s[2].shape[0] for s in spots)
    rgb = np.zeros((y1 - y0, x1 - x0, 3), np.float32)
    a = np.zeros((y1 - y0, x1 - x0), np.float32)
    for x, y, own, alpha in spots:
        h, w = own.shape[:2]
        box = np.s_[y - y0:y - y0 + h, x - x0:x - x0 + w]
        over = np.ones((h, w), np.float32) if alpha is None else alpha.astype(np.float32) / 255
        total = over + a[box] * (1 - over)
        mix = own[:, :, :3] * over[:, :, None] + rgb[box] * (a[box] * (1 - over))[:, :, None]
        rgb[box] = mix / np.maximum(total, 1e-4)[:, :, None]
        a[box] = total
    pic = np.clip(rgb + 0.5, 0, 255).astype(np.uint8), (a * 255 + 0.5).astype(np.uint8), fitz.Rect(x0, y0, x1, y1) * ~to_px
    now = apart.now
    pad = 40
    X0, Y0, X1, Y1 = max(0, x0 - pad), max(0, y0 - pad), min(img.shape[1], x1 + pad), min(img.shape[0], y1 + pad)
    n, o = (v[Y0:Y1, X0:X1] for v in (now, img))
    if n.ndim == 2:
        n, o = (np.repeat(v[:, :, None], 3, axis=2) for v in (n, o))
    changed = (np.abs(n[:, :, :3].astype(np.int16) - o[:, :, :3].astype(np.int16)).max(axis=2) > 0).astype(np.uint8)
    import cv2
    changed = cv2.dilate(changed, np.ones((3, 3), np.uint8)) * 255
    return pic, (n[:, :, :3].copy(), changed, fitz.Rect(X0, Y0, X1, Y1) * ~to_px)


def to_look(got, derotation) -> tuple:
    """group_picture()'s arrays as the canvas paints them (page coordinates)."""
    (rgb, a, where), (rest, changed, there) = got
    out = []
    for r in (where, there):
        r = fitz.Rect(fitz.Point(r.x0, r.y0) * derotation, fitz.Point(r.x1, r.y1) * derotation)
        r.normalize()
        out.append(r)
    return _pixmap(rgb, a), out[0], _pixmap(rest, changed), out[1]


def row_picture(canvas, item, size, page_rgb=None, doc=None) -> QPixmap | None:
    """30 Dec 2026: the small picture in a row of "On this page" (five rows said "Stamp, seal or emblem"): the thing as the page
    shows it, without what lies round it where its outline is known."""
    if canvas.pix is None or page_rgb is None:
        return None
    q = canvas.disp(item.rect).toAlignedRect().translated(-canvas.pix_at)
    q = q.intersected(QRect(0, 0, page_rgb.shape[1], page_rgb.shape[0]))
    if q.width() < 2 or q.height() < 2:
        return None
    part = page_rgb[q.y():q.y() + q.height(), q.x():q.x() + q.width()]
    alpha = None
    thing = getattr(item, "thing", None)
    if thing is not None and getattr(thing, "mask", None) is not None and thing.mask.any():
        import cv2
        m = cv2.dilate((thing.mask > 0).astype(np.uint8), np.ones((3, 3), np.uint8))
        alpha = (np.clip(cv2.resize(m.astype(np.float32), (q.width(), q.height()), interpolation=cv2.INTER_AREA) * 2, 0, 1)
                 * 255).astype(np.uint8)
    elif isinstance(item, pe.ImageItem) and item.part and doc is not None:       # (31 Dec 2026: a part that was lifted: without the page round it)
        import cv2
        po._see(doc, item, 0, 0)
        got = po._cache(doc).get(("alpha", item.xref))
        if got is not None:
            alpha = (np.clip(cv2.resize(got[0].astype(np.float32), (q.width(), q.height()), interpolation=cv2.INTER_AREA) * 2, 0, 1)
                     * 255).astype(np.uint8)
    own = _pixmap(part, alpha).scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out = QPixmap(size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.drawPixmap((size.width() - own.width()) // 2, (size.height() - own.height()) // 2, own)
    p.end()
    return out


def _fitted(own: QPixmap, size) -> QPixmap:
    own = own.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out = QPixmap(size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.drawPixmap((size.width() - own.width()) // 2, (size.height() - own.height()) // 2, own)
    p.end()
    return out


def own_picture(doc, item, size) -> QPixmap | None:
    """31 Dec 2026: the row of a hidden thing shows it from its own pixels, faded."""
    own = _own_pixels(doc, item, "RangvoMask")
    if own.isNull():
        return None
    out = QPixmap(size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setOpacity(0.45)
    p.drawPixmap(0, 0, _fitted(own, size))
    p.end()
    return out


def group_row_picture(canvas, doc, items, size, page_rgb) -> QPixmap | None:
    """31 Dec 2026: a group's row shows all its things and nothing of what lies between them."""
    from . import part_outline
    if canvas.pix is None or page_rgb is None:
        return None
    box = fitz.Rect(items[0].rect)
    for i in items:
        box |= fitz.Rect(i.rect)
    q = canvas.disp(box).toAlignedRect().translated(-canvas.pix_at).intersected(QRect(0, 0, page_rgb.shape[1], page_rgb.shape[0]))
    if q.width() < 2 or q.height() < 2:
        return None
    path = part_outline.path(part_outline.together(doc, items))
    part = _pixmap(page_rgb[q.y():q.y() + q.height(), q.x():q.x() + q.width()])
    if path is None:
        return _fitted(part, size)
    from PySide6.QtGui import QTransform
    m = canvas.to_disp
    path = QTransform(m.a, m.b, m.c, m.d, m.e - canvas.pix_at.x() - q.x(), m.f - canvas.pix_at.y() - q.y()).map(path)
    own = QPixmap(q.size())
    own.fill(Qt.transparent)
    p = QPainter(own)
    p.setRenderHint(QPainter.Antialiasing)
    p.setClipPath(path)
    p.drawPixmap(0, 0, part)
    p.end()
    return _fitted(own, size)


def page_array(canvas):
    """What the canvas shows, as an array for row_picture()."""
    return None if canvas.pix is None else _array(canvas.pix)


def small_icon(icon, size) -> QPixmap:
    """An ordinary icon in the room of a row picture: the names stand under each other."""
    out = QPixmap(size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    own = icon.pixmap(16, 16)
    p.drawPixmap(QRectF((size.width() - 16) / 2, (size.height() - 16) / 2, 16, 16), own, QRectF(own.rect()))
    p.end()
    return out
