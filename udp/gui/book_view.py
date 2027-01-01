"""The open-book look of the Reader's two-page view with the page curl (Phase 48; the 3-D flip of Phase 48 was replaced
by the real page curl of page_curl.py in Phase 49): cover boards, the stack of pages on each side (thicker on the side
you've read), the curve into the spine.

Pages pair like a printed book: page 1 alone on the right (inside the front cover on the left), then 2–3, 4–5 …
Everything is painted from the page pictures the reader already renders, so it works with every reading theme.
`edge_zone` says where a page can be taken by its outer edge to turn it.

Phase 50 – where you are, at a glance (the owner: "a book reader knows without the page number whether he has read
more or less than half – right now it always looks like more than half"): the blocks of pages on each side have the
book's real thickness (`block_thickness`, from its page count) split by how far you have read – before the middle a
thin wedge on the left and a thick block on the right, past it the other way round – their front and outer edges
seen as layered paper; the pages bow up out of the spine, more on the thicker (higher) side, and the higher side
throws a soft shadow onto the lower one at the spine (`_shade_spine(strength)`). And the paper itself (`PAPERS`):
plain white, uncoated offset, coated glossy, cream offset or recycled – its tone, grain / fibre flecks and how much
the bend of a turning page shines (`paper_image`, `sheen`). Both have a switch in Settings → Library.
"""
from __future__ import annotations

import random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainter, QPen, QPolygonF


BOARD = 16          # the cover board showing around the pages
STACK = 7           # (kept for older callers) – Phase 50 draws the real thickness instead, see block_thickness
EDGE = 0.22         # the outer part of a page that turns it when clicked
DEPTH = 0.09        # the thickest book's block of pages, as a share of the page width (≈ 360 pages and more)
PER_PAGE = 0.2      # thickness of one leaf, in pixels per 400 px of page width (exaggerated so a slim book shows it too)
SIDE_DX, SIDE_DY = 0.85, 0.45   # how much of a block's outer / front edge the eye sees (a reader above the book)

# Phase 50: the paper the pages are printed on (applied with the "Normal" reading theme; other themes keep theirs).
# tint – multiplied into the page (white paper takes it, print stays dark); edge – colour of the page block's edges;
# grain / flecks – texture; sheen – how much the bend of a turning page shines (1 = as before).
PAPERS = {
    "white": {"name": "Plain white (as before)", "tint": None, "edge": "#ebe8e1", "grain": 0, "flecks": 0, "sheen": 1.0},
    "offset": {"name": "Uncoated offset (matte)", "tint": "#fcfaf5", "edge": "#e7e2d7", "grain": 7, "flecks": 0,
               "sheen": 0.55},
    "glossy": {"name": "Coated glossy (art paper)", "tint": "#ffffff", "edge": "#f3f3f1", "grain": 0, "flecks": 0,
               "sheen": 1.9},
    "cream": {"name": "Cream offset", "tint": "#f7efdc", "edge": "#e6d9bb", "grain": 6, "flecks": 0, "sheen": 0.5},
    "recycled": {"name": "Recycled", "tint": "#eeeadf", "edge": "#d8d2c3", "grain": 12, "flecks": 1, "sheen": 0.4},
}
_TEXTURES: dict = {}


def paper(kind: str) -> dict:
    return PAPERS.get(kind or "offset", PAPERS["offset"])


def _texture(kind: str) -> QImage | None:
    """A 256 × 256 tile of the paper's grain (and fibre flecks for recycled paper) – the same every time."""
    pp = paper(kind)
    if not pp["grain"] and not pp["flecks"]:
        return None
    if kind not in _TEXTURES:
        rnd = random.Random(f"paper-{kind}")
        img = QImage(256, 256, QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        q = QPainter(img)
        q.setPen(Qt.NoPen)
        for _ in range(9000):                                   # grain: tiny light and dark specks
            v = rnd.choice((0, 255))
            q.setBrush(QColor(v, v, v, rnd.randint(1, pp["grain"])))
            q.drawRect(rnd.randrange(256), rnd.randrange(256), 1, 1)
        if pp["flecks"]:                                        # recycled: little fibres of other papers
            q.setRenderHint(QPainter.Antialiasing)
            for _ in range(26):
                c = rnd.choice(((120, 100, 80), (90, 90, 100), (140, 120, 90)))
                q.setPen(QPen(QColor(*c, rnd.randint(30, 70)), rnd.choice((0.6, 0.9))))
                x, y = rnd.uniform(0, 256), rnd.uniform(0, 256)
                q.drawLine(QPointF(x, y), QPointF(x + rnd.uniform(-3, 3), y + rnd.uniform(-3, 3)))
        q.end()
        _TEXTURES[kind] = img
    return _TEXTURES[kind]


def warm(kind: str) -> None:
    """Phase 143: the paper's grain made in a thread when the Reader is made, not while the first book opens (9,000 specks)."""
    import threading
    if kind not in _TEXTURES:
        threading.Thread(target=_texture, args=(kind,), daemon=True, name="paper-grain").start()


def paper_image(img: QImage, kind: str) -> QImage:
    """The rendered page on the chosen paper: its tone multiplied in (print stays dark) and its texture over it."""
    pp = paper(kind)
    tex = _texture(kind)
    if not pp["tint"] and tex is None:
        return img
    out = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    q = QPainter(out)
    if pp["tint"]:
        q.setCompositionMode(QPainter.CompositionMode_Multiply)
        q.fillRect(out.rect(), QColor(pp["tint"]))
        q.setCompositionMode(QPainter.CompositionMode_SourceOver)
    if tex is not None:
        q.fillRect(out.rect(), QBrush(tex))
    q.end()
    return out


def block_thickness(count: int, pw: float) -> float:
    """The whole book's block of pages, in pixels: from its page count (a leaf is two pages), at least a few pixels,
    at most DEPTH of the page width."""
    leaves = max(1, count) / 2
    return max(3.0, min(pw * DEPTH, leaves * PER_PAGE * 2 * pw / 400))


def sides(count: int, left, pw: float) -> tuple[float, float]:
    """(left, right) block thickness for the opening whose left page is `left` (None: the cover alone)."""
    total = block_thickness(count, pw)
    if left is None:
        return 0.0, total
    if left == BACK:                                   # closed at the back: every leaf on the left
        return total, 0.0
    frac = max(0.0, min(1.0, (left + 1) / max(1, count)))
    return total * frac, total * (1 - frac)


def bow(canvas, side: str) -> float:
    """0..1 – how high this side stands (its share of the pages): the thick side bows more out of the spine."""
    geo = canvas.book_geo
    r = canvas.r
    if not geo or not r.doc or not getattr(r.s, "reader_book_depth", True):
        return 0.5
    tl, tr = sides(r.doc.page_count, geo.get("left"), geo["pw"])
    t = tl if side == "left" else tr
    return t / max(1e-6, tl + tr)


BACK = "back"       # Phase 52: the back cover (made by the app – most PDFs have none), seen when the book is closed
BLANK = "blank"     # Phase 52: an empty right-hand page after an odd last page (as in a printed book)


def spread(page: int, count: int) -> tuple:
    """(left, right) of the book at `page` (0-based). Phase 52: page 0 = the book **closed**, its cover alone (no
    inside cover, nothing on the left); `page == count` = the book closed at the back: the back cover alone on the
    left. In between, pages pair as printed: (1, 2), (3, 4) … – an odd last page gets an empty page beside it, so
    there is always a right-hand page to turn when closing the book."""
    if count <= 0:
        return None, None
    if page >= count:
        return BACK, None
    page = max(0, page)
    if page == 0:
        return None, 0
    left = page if page % 2 == 1 else page - 1
    right = left + 1 if left + 1 < count else BLANK
    return left, right


def turn_target(page: int, count: int, direction: int) -> int | None:
    """The page to go to for one turn forward (+1) or back (-1); None at either end. Turning on from the last
    opening closes the book (→ `count`); turning back from there opens it at the last opening."""
    if count <= 0:
        return None
    left, right = spread(page, count)
    if direction > 0:
        if left == BACK:
            return None
        last = right if isinstance(right, int) else left
        nxt = (last if isinstance(last, int) else -1) + 1
        return nxt if nxt <= count else None
    if left == BACK:
        return spread(count - 1, count)[0] if count > 1 else 0
    first = left if isinstance(left, int) else right
    prev = (first if isinstance(first, int) else 0) - 1
    return prev if prev >= 0 else None


def _page_rect(geo: dict, side: str, pm) -> QRectF:
    dpr = pm.devicePixelRatio() or 1.0
    w, h = pm.width() / dpr, pm.height() / dpr
    x = geo["spine"] - w if side == "left" else geo["spine"]
    return QRectF(x, geo["top"], w, h)


def _shade_spine(p: QPainter, r: QRectF, side: str, strength: float = 0.5):
    """The paper curving into the spine (darker towards it) and a soft light on the outer half. Phase 50:
    `strength` 0..1 = how high this side stands – the thicker side bows more (a wider, deeper fall into the spine
    and a soft light on the crest of the bow); the thinner, lower side lies flatter and gets a little of the higher
    side's shadow right at the spine."""
    s = max(0.0, min(1.0, strength))
    sx = r.right() if side == "left" else r.left()
    sign = -1 if side == "left" else 1
    reach = r.width() * 0.16 * (0.8 + 0.5 * s)
    g = QLinearGradient(sx, 0, sx + sign * reach, 0)
    g.setColorAt(0.0, QColor(0, 0, 0, int(92 * (0.75 + 0.5 * s))))
    g.setColorAt(0.35, QColor(0, 0, 0, int(34 * (0.75 + 0.5 * s))))
    g.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.fillRect(r, g)
    if s > 0.55:                                   # the crest of the bow catches the light
        crest = r.width() * 0.2 * (0.8 + 0.5 * s)
        hl = QLinearGradient(sx + sign * crest * 0.55, 0, sx + sign * crest * 1.55, 0)
        a = int(26 * (s - 0.55) / 0.45)
        hl.setColorAt(0.0, QColor(255, 255, 255, 0))
        hl.setColorAt(0.5, QColor(255, 255, 255, a))
        hl.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(r, hl)
    if s < 0.45:                                   # the higher side's shadow falls on this lower page
        w = r.width() * 0.07 * (0.45 - s) / 0.45 + 2
        sh = QLinearGradient(sx, 0, sx + sign * w, 0)
        sh.setColorAt(0.0, QColor(0, 0, 0, int(60 * (0.45 - s) / 0.45)))
        sh.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(r, sh)
    g2 = QLinearGradient(r.left() if side == "left" else r.right(), 0, r.center().x(), 0)
    g2.setColorAt(0.0, QColor(0, 0, 0, 12))
    g2.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(r, g2)


def _block(p: QPainter, spine: float, top: float, pw: float, ph: float, t: float, side: str, edge: QColor):
    """One block of pages under a page: its outer edge and its front (bottom) edge as layered paper, thinning to
    nothing at the spine where the leaves are bound."""
    if t < 0.6:
        return
    dx, dy = t * SIDE_DX, t * SIDE_DY
    sgn = -1 if side == "left" else 1
    outer = spine + sgn * pw
    poly = QPolygonF([QPointF(outer, top), QPointF(outer + sgn * dx, top + dy * 0.6),
                      QPointF(outer + sgn * dx, top + ph + dy), QPointF(spine + sgn * 2, top + ph + dy * 0.35),
                      QPointF(spine, top + ph)])
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(edge)
    p.drawPolygon(poly)
    p.setClipRect(QRectF(min(spine, outer + sgn * dx) - 2, top - 2, abs(outer + sgn * dx - spine) + 4, ph + dy + 4))
    layers = max(2, int(t / 1.6))                       # the leaves, seen edge-on
    for i in range(1, layers + 1):
        f = i / (layers + 1)
        c = QColor(edge).darker(116 + int(18 * f) + (10 if i % 4 == 0 else 0))   # (uneven, like real leaves)
        c.setAlpha(210)
        p.setPen(QPen(c, 0.6))
        ox, oy = outer + sgn * dx * f, top + dy * 0.6 * f
        p.drawLine(QPointF(ox, oy), QPointF(ox, top + ph + dy * f))          # outer edge
        p.drawLine(QPointF(spine + sgn * 2 * f, top + ph + dy * 0.35 * f), QPointF(ox, top + ph + dy * f))   # front
    p.setPen(QPen(QColor(255, 255, 255, 120), 0.8))       # light catching the top leaf's edge
    p.drawLine(QPointF(outer, top), QPointF(outer, top + ph))
    shade = QLinearGradient(0, top + ph, 0, top + ph + dy)   # the front edge a little in shadow, darker below
    shade.setColorAt(0.0, QColor(0, 0, 0, 10))
    shade.setColorAt(1.0, QColor(0, 0, 0, 45))
    p.setPen(Qt.NoPen)
    p.setBrush(shade)
    p.drawPolygon(QPolygonF([QPointF(spine, top + ph), QPointF(outer, top + ph),
                             QPointF(outer + sgn * dx, top + ph + dy), QPointF(spine + sgn * 2, top + ph + dy * 0.35)]))
    p.restore()


_KEEP = object()


def paint(canvas, p: QPainter, left=_KEEP, right=_KEEP) -> None:
    """The open book with `left` / `right` pages (default: the opening on screen; None = the inside of a cover)."""
    geo = canvas.book_geo
    r = canvas.r
    if not geo or not r.doc:
        return
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    count = r.doc.page_count
    spine, top, pw, ph = geo["spine"], geo["top"], geo["pw"], geo["ph"]
    left = geo["left"] if left is _KEEP else left
    right = geo["right"] if right is _KEEP else right

    # ---- the book: shadow on the desk, the cover boards, the blocks of pages (Phase 50: their real thickness,
    #      split by how far you have read)
    depth = bool(getattr(r.s, "reader_book_depth", True))
    if depth:
        tl, tr = sides(count, left, pw)
        tmax = block_thickness(count, pw)
    else:
        tl = tr = tmax = 0.0
    # Phase 52: no cover boards – the book's own cover is its binding. Only a soft shadow on the desk under what
    # lies there (both pages, or the closed book's one cover).
    xl = spine - pw - tl * SIDE_DX if left is not None else spine
    xr = spine + pw + tr * SIDE_DX if right is not None else spine
    if xr > xl:
        under = QRectF(xl, top, xr - xl, ph + tmax * SIDE_DY)
        p.setPen(Qt.NoPen)
        for i, a in ((9, 10), (5, 16), (2, 24)):
            p.setBrush(QColor(0, 0, 0, a))
            p.drawRoundedRect(under.adjusted(-i * 0.4, i * 0.5, i * 0.4, i * 1.1), 4, 4)
    kind = getattr(r.s, "reader_paper", "offset") if r.theme == "Normal" else "white"
    edge = QColor(paper(kind)["edge"]) if r.theme == "Normal" else QColor(canvas.paper_color()).darker(112)
    if depth:
        _block(p, spine, top, pw, ph, tl, "left", edge)
        _block(p, spine, top, pw, ph, tr, "right", edge)
    else:                                                # the old few page edges (switch off in Settings)
        frac = 1.0 if left == BACK else (max(left if isinstance(left, int) else 0, 0)) / max(1, count - 1)
        n_left = int(round(STACK * frac)) if left is not None else 0
        n_right = int(round(STACK * (1 - frac))) if right is not None else 0
        line = QColor(canvas.paper_color()).darker(135)
        for n, sgn in ((n_left, -1), (n_right, 1)):
            for i in range(n, 0, -1):
                rr = QRectF(spine - pw - i * 1.6 if sgn < 0 else spine + i * 1.6, top + i * 0.7, pw, ph)
                p.setBrush(edge)
                p.setPen(QPen(line, 0.6))
                p.drawRect(rr)
    strength = {"left": (tl / (tl + tr)) if depth and tl + tr else 0.5,
                "right": (tr / (tl + tr)) if depth and tl + tr else 0.5}

    closed = left is None or right is None               # Phase 52: the book closed – one cover, no spine fold

    def draw_page(idx, side, shade=0.0):
        if idx is None:                                  # (nothing there: the book is closed on this side)
            return
        pm = canvas.pixmap(idx, r.zoom)
        rr = _page_rect(geo, side, pm)
        p.drawPixmap(rr.topLeft(), pm)
        if isinstance(idx, int):
            for hr in r.hits_on(idx):
                p.fillRect(canvas.to_widget(idx, hr), QColor(255, 200, 0, 90))
        if closed:
            _hinge(p, rr, side)
        else:
            _shade_spine(p, rr, side, strength[side])
        if shade > 0:
            p.fillRect(rr, QColor(0, 0, 0, int(140 * shade)))

    draw_page(left, "left")
    draw_page(right, "right")
    if not closed:
        paint_spine(canvas, p)


def _hinge(p: QPainter, r: QRectF, side: str):
    """A closed book's cover: the slight groove where it bends at the spine, and the spine's rounded edge."""
    sx = r.left() if side == "right" else r.right()
    sign = 1 if side == "right" else -1
    g = QLinearGradient(sx, 0, sx + sign * r.width() * 0.06, 0)
    g.setColorAt(0.0, QColor(0, 0, 0, 70))
    g.setColorAt(0.35, QColor(255, 255, 255, 26))
    g.setColorAt(0.7, QColor(0, 0, 0, 22))
    g.setColorAt(1.0, QColor(0, 0, 0, 0))
    p.fillRect(r, g)


def back_cover(front_img: QImage, w: int, h: int, title: str, author: str, blurb: str) -> QImage:
    """Phase 52: a back cover for books that have none – the front cover's own colour (its average, a little deeper),
    with the title, the book's description and the author, as on a printed book."""
    img = QImage(max(1, w), max(1, h), QImage.Format_ARGB32_Premultiplied)
    base = QColor("#5a3d2b")
    if front_img is not None and not front_img.isNull():
        tiny = front_img.scaled(1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        base = QColor(tiny.pixel(0, 0))
        hh, ss, vv, _a = base.getHsv()
        base.setHsv(hh, min(255, int(ss * 1.05)), max(40, int(vv * 0.78)))
    img.fill(base)
    q = QPainter(img)
    q.setRenderHint(QPainter.Antialiasing)
    q.setRenderHint(QPainter.TextAntialiasing)
    shade = QLinearGradient(0, 0, w, 0)                    # light from the left, the spine on the right
    shade.setColorAt(0.0, QColor(255, 255, 255, 18))
    shade.setColorAt(0.9, QColor(0, 0, 0, 20))
    shade.setColorAt(1.0, QColor(0, 0, 0, 60))
    q.fillRect(img.rect(), shade)
    light = base.lightness() > 150
    ink = QColor(30, 25, 20) if light else QColor(250, 244, 228)
    soft = QColor(ink)
    soft.setAlpha(190)
    m = w * 0.1
    q.setPen(QPen(QColor(ink.red(), ink.green(), ink.blue(), 70), max(1.0, w / 400)))
    q.setBrush(Qt.NoBrush)
    q.drawRect(QRectF(w * 0.045, w * 0.045, w * 0.91, h - w * 0.09))
    from PySide6.QtGui import QFont
    f = QFont("Georgia")
    f.setStyleHint(QFont.Serif)
    f.setPixelSize(max(10, int(w * 0.055)))
    f.setBold(True)
    q.setFont(f)
    q.setPen(ink)
    tb = QRectF(m, h * 0.1, w - 2 * m, h * 0.16)
    q.drawText(tb, int(Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap), title or "")
    if blurb:
        f2 = QFont("Georgia")
        f2.setStyleHint(QFont.Serif)
        f2.setPixelSize(max(8, int(w * 0.034)))
        q.setFont(f2)
        q.setPen(soft)
        text = " ".join(blurb.split())
        if len(text) > 900:
            text = text[:900].rsplit(" ", 1)[0] + " …"
        q.drawText(QRectF(m, h * 0.3, w - 2 * m, h * 0.5), int(Qt.AlignJustify | Qt.TextWordWrap), text)
    if author:
        f3 = QFont("Georgia")
        f3.setStyleHint(QFont.Serif)
        f3.setPixelSize(max(9, int(w * 0.04)))
        f3.setItalic(True)
        q.setFont(f3)
        q.setPen(ink)
        q.drawText(QRectF(m, h * 0.84, w - 2 * m, h * 0.06), int(Qt.AlignHCenter | Qt.AlignVCenter), author)
    q.end()
    return img


def paint_spine(canvas, p: QPainter) -> None:
    geo = canvas.book_geo
    if not geo:
        return
    p.save()
    p.resetTransform()
    p.setClipping(False)
    p.setPen(QPen(QColor(0, 0, 0, 70), 1.2))
    p.drawLine(QPointF(geo["spine"], geo["top"]), QPointF(geo["spine"], geo["top"] + geo["ph"]))
    p.restore()


def decorated(pm, side: str, strength: float = 0.5):
    """Phase 49c: a copy of a page picture with the paper's curve into the spine painted in (`side` "left"/"right"
    – where the spine is), for a turning sheet: the mark then bends and moves with the paper. Phase 50: `strength`
    as in `_shade_spine` (how high that side stands)."""
    from PySide6.QtGui import QPixmap
    dpr = pm.devicePixelRatio() or 1.0
    out = QPixmap(pm)
    q = QPainter(out)
    _shade_spine(q, QRectF(0, 0, pm.width() / dpr, pm.height() / dpr), side, strength)
    q.end()
    return out


def edge_zone(canvas, pos) -> int:
    """+1 / -1 when `pos` is on the outer edge of the right / left page (a click there turns), else 0."""
    geo = canvas.book_geo
    if not geo:
        return 0
    x, y = pos.x(), pos.y()
    if not (geo["top"] <= y <= geo["top"] + geo["ph"]):
        return 0
    reach = BOARD + geo["pw"] * DEPTH                    # (the page block beside the page counts as its edge too)
    if geo["spine"] + geo["pw"] * (1 - EDGE) <= x <= geo["spine"] + geo["pw"] + reach:
        return 1
    if geo["spine"] - geo["pw"] - reach <= x <= geo["spine"] - geo["pw"] * (1 - EDGE):
        return -1
    return 0


__all__ = ["spread", "turn_target", "paint", "paint_spine", "decorated", "edge_zone", "BOARD", "STACK", "PAPERS", "BACK", "BLANK",
           "back_cover",
           "paper", "paper_image", "block_thickness", "sides", "bow"]
