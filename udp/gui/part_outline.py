"""31 Dec 2026 – the exact outline of a thing on the page (the owner: "shows its exact outline before I click, not only a box").

A part of a scan has its own mask, a picture lifted out of it its see-through layer: from that come the lines round it, in the
coordinates of the page. A whole group gets one line round all of it. What has no such mask keeps its box (None here).

The line keeps to what can be seen (31 Dec, the owner: "the two lines of the border has gone over the logo"): where the seal lies on
the border, the border's line ends at the seal – drawn on across it, it looked like damage to the page. The border itself still
goes on behind the seal: moved, it is whole."""
from __future__ import annotations

import pymupdf as fitz
from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainterPath, QPolygonF

from .. import edges
from .. import page_objects as po
from .. import pdf_edit as pe
from ..scan_parts import CLEAR, RIM

MOST = 3200                      # a part is looked at in at most this many pixels a side (a scan's own: scan_parts.MOST is 3000)


def _lines(field, keep_holes: float = 0.004, ends=()) -> list:
    """The lines round something: [(points, is it a hole)]. `field`: how much of each pixel is its own (0 … 1), or a plain mask. Specks and
    the smallest gaps inside a drawing are no outline; nothing is joined across a gap (31 Dec: steps and boxes beside the seal)."""
    h, w = field.shape
    return [(c + 0.5, hole) for c, hole in edges.contour(field, max(60.0, min(1200.0, keep_holes * h * w)), ends=ends)]


def _small(field):
    """(the field, not too big; how many of its own pixels one of these is)."""
    import cv2
    import numpy as np
    f = max(1, -(-max(field.shape) // MOST))
    if f == 1:
        return field, 1
    h, w = (-(-n // f) * f for n in field.shape)
    m = np.zeros((h, w), np.float32)
    m[:field.shape[0], :field.shape[1]] = field
    return cv2.resize(m, (w // f, h // f), interpolation=cv2.INTER_AREA), f


def _of_part(doc, it) -> list | None:
    t = it.thing
    with po.softly():                                        # (a search may be running: the pointer doesn't wait for it)
        there = {id(o.thing) for o in po.scan_pictures(doc, it.page) if po._exact(o)} if t.above or t.fills else set()
    over = [q for q in t.above if id(q) in there]            # what still lies on it
    shows = [f for f in t.fills if not any(id(q) in there for q in f.by)]    # what lay behind parts that are out shows now
    key = tuple(id(q) for q in over), len(shows)
    kept = getattr(t, "_lines", None)
    if kept is None or kept[0] != key:
        import cv2
        import numpy as np
        x0, y0, x1, y1 = t.box
        for f in shows:
            x0, y0, x1, y1 = min(x0, f.box[0]), min(y0, f.box[1]), max(x1, f.box[2]), max(y1, f.box[3])
        x0, y0, x1, y1 = x0 - RIM, y0 - RIM, x1 + RIM, y1 + RIM
        m = np.zeros((y1 - y0, x1 - x0), np.float32)

        def lay(one, x, y):
            at = np.s_[y - y0:y - y0 + one.shape[0], x - x0:x - x0 + one.shape[1]]
            m[at] = np.maximum(m[at], one)
        own = t.edge.astype(np.float32) / 255
        lay(own, t.box[0] - RIM, t.box[1] - RIM)
        for f in shows:
            lay(f.alpha.astype(np.float32) / 255, f.box[0], f.box[1])
        # (where a box lies right on a band, without a light gap, the band's line runs along the box: it is looked at with what goes on
        # behind the box – by itself its end was a wave of a pixel or two)
        boxes = [q for q in over if q.what == "box"]
        for f in t.fills if boxes else ():
            if f.by and all(any(q is o for o in boxes) for q in f.by):
                X0, Y0, X1, Y1 = max(x0, f.box[0]), max(y0, f.box[1]), min(x1, f.box[2]), min(y1, f.box[3])
                if X0 < X1 and Y0 < Y1:
                    a = f.alpha[Y0 - f.box[1]:Y1 - f.box[1], X0 - f.box[0]:X1 - f.box[0]].astype(np.float32) / 255
                    deep = cv2.erode((a > 0.9).astype(np.uint8), np.ones((3, 3), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
                    lay(deep.astype(np.float32), X0, Y0)             # (only well inside: its long edges are its own)
        for q in over:
            a = (max(x0, q.box[0]), max(y0, q.box[1]), min(x1, q.box[2]), min(y1, q.box[3]))
            if a[0] < a[2] and a[1] < a[3]:
                hides = cv2.GaussianBlur(q.solid.astype(np.float32), (0, 0), 0.7, borderType=cv2.BORDER_CONSTANT)
                m[a[1] - y0:a[3] - y0, a[0] - x0:a[2] - x0] *= 1 - hides[a[1] - q.box[1]:a[3] - q.box[1], a[0] - q.box[0]:a[2] - q.box[0]]
        if over:                                             # (its own ink always shows)
            ink = cv2.copyMakeBorder(t.mask.astype(np.uint8), RIM, RIM, RIM, RIM, cv2.BORDER_CONSTANT)
            lay(np.where(ink > 0, own, 0), t.box[0] - RIM, t.box[1] - RIM)
        m, f = _small(m)
        ends = [e for e in t.ends if not any(q.box[0] - 8 < e[:, 0].mean() < q.box[2] + 8 and q.box[1] - 8 < e[:, 1].mean() < q.box[3] + 8 for q in boxes)]
        t._lines = kept = (key, [(c * f + (x0, y0), hole) for c, hole in _lines(m, ends=[(e - (x0, y0)) / f for e in ends] if f == 1 else ())])
    back = doc[it.page].derotation_matrix
    return [(_turned((c - t.at) / it.scale, back), hole) for c, hole in kept[1]]


def _turned(pts, m):
    if m == fitz.Identity:
        return pts
    import numpy as np
    return pts @ np.array([[m.a, m.b], [m.c, m.d]], np.float32) + np.array([m.e, m.f], np.float32)


def _of_mask(mask, rect) -> list:
    m, f = _small(mask)
    r = fitz.Rect(rect)
    k = (r.width / mask.shape[1], r.height / mask.shape[0])
    return [(c * f * k + (r.x0, r.y0), hole) for c, hole in _lines(m)]


def of(doc: fitz.Document, item) -> list | None:
    """[(points in page coordinates, is it a hole)] – None: a thing with no outline but its box."""
    try:
        if po._exact(item):
            return _of_part(doc, item) or None
        if isinstance(item, po.ScanPicture) and item.thing is not None and not doc[item.page].rotation:
            return _of_mask(item.thing.mask > 0, item.rect) or None
        if isinstance(item, pe.ImageItem) and item.xref:
            kept = po._cache(doc)
            over = _over(doc, item)
            key = ("lines", *((i.xref, *(round(v, 1) for v in i.rect)) for i in (item, *over)))
            if key not in kept:
                kept[key] = _of_picture(doc, item, over)
            return kept[key]
    except Exception:  # noqa: BLE001 – (its box, then)
        return None
    return None


def _seen(doc, xref: int):
    """How solid a picture is, 0 … 1 for each pixel (None: all of it, everywhere)."""
    import numpy as np
    kind, v = doc.xref_get_key(xref, "SMask")
    if kind != "xref":
        return None
    m = fitz.Pixmap(doc, int(v.split()[0]))
    return np.frombuffer(m.samples, np.uint8).reshape(m.height, m.stride)[:, :m.width].astype(np.float32) / 255


def _without_light_ring(doc, xref: int, a):
    """How solid a lifted seal is without the clean paper it takes along: to where the colour of its own outer line turns."""
    import cv2
    import numpy as np
    light = np.abs(a - CLEAR / 255) < 0.002
    if not light.any():
        return a
    pix = fitz.Pixmap(doc, xref)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * pix.n].reshape(pix.height, pix.width, pix.n)
    rgb = np.repeat(rgb[:, :, :1], 3, axis=2) if pix.n < 3 else rgb[:, :, :3]
    if rgb.shape[:2] != a.shape:
        return np.where(light, 0, a).astype(np.float32)
    paper = np.median(rgb[light], axis=0).astype(np.float32)
    near = cv2.dilate(light.astype(np.uint8), np.ones((13, 13), np.uint8)) > 0
    ink = np.where((light | (a <= 0.03))[:, :, None], paper, rgb).astype(np.float32)
    strong = edges.strength(ink, np.broadcast_to(paper, ink.shape), np.abs(ink - paper).max(axis=2) > 40)
    line = near & (strong >= 0.5)
    n, lab, st, _c = cv2.connectedComponentsWithStats(line.astype(np.uint8), connectivity=8)
    if n > 1:                                                # (specks are no line)
        line &= (st[:, 4] >= 0.1 * st[1:, 4].max())[lab]
    # what lies outside that line: joined to the light ring without crossing it
    n, lab = cv2.connectedComponents((~line & near).astype(np.uint8), connectivity=4)
    outside = np.isin(lab, np.unique(lab[light])) & (lab > 0)
    rim = outside & (cv2.dilate(line.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)
    return np.where(outside, np.where(rim, np.minimum(a, strong), 0), np.where(line, np.minimum(a, strong), a)).astype(np.float32)


def _over(doc, item) -> list:
    """The pictures that lie on this one, as they are on the page."""
    rows = [i for i in pe.images(doc, item.page) if i.xref]
    at = next((n for n, i in enumerate(rows) if i.xref == item.xref and abs(fitz.Rect(i.rect) & fitz.Rect(item.rect)) > 0), None)
    return [] if at is None else [i for i in rows[at + 1:] if not (fitz.Rect(i.rect) & fitz.Rect(item.rect)).is_empty]


def _of_picture(doc, item, over) -> list | None:
    import cv2
    import numpy as np
    if doc[item.page].rotation:
        return None
    a = _seen(doc, item.xref)
    if a is not None and (item.part or "").startswith("ring "):         # (a seal's line runs round the seal, not round its light ring)
        a = _without_light_ring(doc, item.xref, a)
    if a is None or a.mean() > 0.995 or not a.any():         # (no see-through part: a photo)
        return None
    r = fitz.Rect(item.rect)
    kx, ky = a.shape[1] / r.width, a.shape[0] / r.height
    for i in over:
        q = fitz.Rect(i.rect)
        m = _seen(doc, i.xref)
        m = np.ones((1, 1), np.float32) if m is None else m
        x0, y0, x1, y1 = (round(v) for v in ((q.x0 - r.x0) * kx, (q.y0 - r.y0) * ky, (q.x1 - r.x0) * kx, (q.y1 - r.y0) * ky))
        if x1 <= x0 or y1 <= y0 or (x1 - x0) * (y1 - y0) > 60_000_000:
            continue
        m = cv2.resize(m, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
        X0, Y0, X1, Y1 = max(0, x0), max(0, y0), min(a.shape[1], x1), min(a.shape[0], y1)
        if X0 < X1 and Y0 < Y1:
            a[Y0:Y1, X0:X1] *= 1 - m[Y0 - y0:Y1 - y0, X0 - x0:X1 - x0]
    return _of_mask(a, item.rect) or None


def together(doc: fitz.Document, items: list) -> list | None:
    """One line round all of these."""
    import cv2
    import numpy as np
    rows = []
    for it in items:
        got = of(doc, it)
        if got is None:
            r = fitz.Rect(it.box if isinstance(it, pe.TextBlock) else it.rect)
            got = [(np.array([[r.x0, r.y0], [r.x1, r.y0], [r.x1, r.y1], [r.x0, r.y1]], np.float32), False)]
        rows.append(got)
    if len(rows) < 2:
        return rows[0] if rows else None
    every = np.concatenate([c for g in rows for c, _h in g])
    x0, y0 = every.min(axis=0) - 2
    x1, y1 = every.max(axis=0) + 2
    k = min(3.0, MOST / max(1.0, x1 - x0, y1 - y0))
    m = np.zeros((int((y1 - y0) * k) + 2, int((x1 - x0) * k) + 2), np.uint8)       # (soft edges, so that the line stays smooth)
    for g in rows:
        one = np.zeros_like(m)
        for hole in (False, True):
            polys = [np.round((c - (x0, y0)) * k * 8).astype(np.int32) for c, h in g if h == hole]
            for q in polys:
                cv2.fillPoly(one, [q], 0 if hole else 255, lineType=cv2.LINE_AA, shift=3)
        m = cv2.add(m, one)
    return [(c / k + (x0, y0), hole) for c, hole in _lines(m.astype(np.float32) / 255)] or None


def path(lines: list | None) -> QPainterPath | None:
    if not lines:
        return None
    out = QPainterPath()
    for pts, _hole in lines:
        out.addPolygon(QPolygonF([QPointF(float(x), float(y)) for x, y in pts]))
        out.closeSubpath()
    return out
