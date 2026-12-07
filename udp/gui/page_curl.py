"""A real page curl (Phase 49) – the paper bends round a curve that follows your mouse, like Moon+ Reader's curl.

The model is the one page-turn engines use: the sheet is a flat page laid over a **cylinder**. You hold a point
`G` of the page's outer edge and pull it to `D`. In a frame whose x-axis points from D back to G, everything with
x < a stays flat; the next πR of paper wraps round the cylinder (radius R) – its picture is squeezed by
sin(t/R) and, past the cylinder's top, shows the **back of the sheet** going the other way; the rest lies flat again
upside down, on top. `a` is chosen so the held point lands exactly under the pointer:

    a = -(d + πR) / 2      with d = |G − D|  and  R = min(R₀, d / π)   (a small pull makes a tight curl)

Drawing: the page under the sheet first, then the flat part of the sheet, a soft shadow the curl casts on the page
below (on that page only), then the curl itself as thin strips (each strip an affine map of the page picture) with
one smooth light-and-shade laid over the whole bend, and the flat back on top. Phase 49b/49c (the owner's reviews):
**no lines** on the turning sheet – the book's spine line and the paper's curve into the spine are drawn under the
sheet (and on its flat parts), never across it, and the bend's shade is one continuous gradient (49b had removed it
altogether, which made the fold read as a cut and the sheet seem to slide off the spine; 49c brings it back, gentler
and without the per-strip steps and doubled seams that showed as lines in 49). In two-page view the back of the sheet is the next
left-hand page (as in a printed book); in single-page view it is the paper's back with the page showing faintly
through.

The pointer is limited so the sheet never tears from the spine (the held point keeps its distance from the spine's
top and bottom corners), and the curl's radius so it never lifts the bound edge (Phase 49d: the page lands exactly
on its place – the curl tightens to nothing as it comes down). The sheet tilts freely as you pull up or down – it swings from the spine like real paper
(Phase 49b's tilt limit was removed in 49c: it made the turned part slide sideways like a loose card). Letting go finishes the turn when pulled past a third of the way (or flicked), else the
page falls back. A key / button / click plays the same curl by itself from the bottom corner.

Turning back is the same curl of the previous sheet played the other way: you take the left page's edge (or, in
single-page view, the left edge) and pull it to the right.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPolygonF, QTransform

STRIPS = 30            # at least; up to 48 for a large curl, so each strip is only a few pixels wide
BIG = 100000.0


def geometry(g: QPointF, d: QPointF, width: float, r0: float, anchors=()):
    """(e, a, R, dist): e = unit vector from D to G (the frame's x-axis), the curl's start `a`, its radius `R`.

    `anchors` – the points where the sheet is bound (the spine's top and bottom corners). Phase 49d: the curl may
    never lift them – the radius is kept small enough that they stay in the flat part (frame x ≤ a). So as the page
    comes down onto its place the curl tightens to nothing and the sheet lands exactly on the opposite page; before,
    a curl of full size was left at the spine, the paper rolled into it was missing from the flat part (the page
    landed short, with a strip of the old page showing at the spine), and pulled at a slant it lifted the bound
    edge so the page landed shifted and tilted (owner's screenshots, 1 Nov 2026)."""
    vx, vy = g.x() - d.x(), g.y() - d.y()
    dist = math.hypot(vx, vy)
    if dist < 0.5:
        return (1.0, 0.0), 0.0, 0.0, 0.0
    e = (vx / dist, vy / dist)
    r = min(r0, dist / math.pi)
    for c in anchors:                                   # keep the bound edge down: its frame x must stay ≤ a
        cx = (c.x() - g.x()) * e[0] + (c.y() - g.y()) * e[1]
        r = min(r, max(0.0, (-2.0 * cx - dist) / math.pi))
    a = -(dist + math.pi * r) / 2
    return e, a, r, dist


def frame(g: QPointF, e) -> QTransform:
    """Frame (x along e, y across) → widget."""
    ex, ey = e
    return QTransform(ex, ey, -ey, ex, g.x(), g.y())


def constrain(d: QPointF, g: QPointF, spine_top: QPointF, spine_bottom: QPointF) -> QPointF:
    """Keep the pulled point within reach of the spine's corners (the paper doesn't stretch or tear)."""
    for c in (spine_top, spine_bottom):
        limit = math.hypot(g.x() - c.x(), g.y() - c.y())
        dx, dy = d.x() - c.x(), d.y() - c.y()
        dist = math.hypot(dx, dy)
        if dist > limit > 0:
            d = QPointF(c.x() + dx / dist * limit, c.y() + dy / dist * limit)
    return d


class Curl:
    """One page turn – dragged or played. `front` = the page that turns; `back` = what is printed on its back
    (two-page view) or None (single page: the paper's back); `under` = the page revealed; `left` = the left-hand
    page of the opening underneath (two-page view)."""

    def __init__(self, canvas, *, before: int, after: int, front, back, under, left, rect: QRectF,
                 spine: float, g: QPointF, start_at_end: bool, two_pages: bool):
        self.canvas = canvas
        self.before, self.after = before, after       # the reader's page before / after this turn completes
        self.front, self.back, self.under, self.left = front, back, under, left
        self.rect = rect                                # where the turning page lies (widget coordinates)
        self.spine = spine
        self.two = two_pages
        self.g = g
        self.end = QPointF(2 * spine - g.x(), g.y())     # the held point's place when the page is turned over
        self.d = QPointF(self.end) if start_at_end else QPointF(g)
        self.started_at_end = start_at_end              # (a backward turn: the sheet starts turned over)
        self.r0 = max(18.0, rect.width() * 0.13)
        self.anim: QVariantAnimation | None = None
        self.done_cb = None
        self.result = None                              # "after" | "before" once it has settled
        self.heading = ""                               # "after" | "before" while it is settling
        self.sheen = 1.0                                # Phase 50: how much the bend shines (the paper's kind)

    # ---- where things are
    def progress(self) -> float:
        span = self.end.x() - self.g.x()
        return 0.0 if not span else max(0.0, min(1.0, (self.d.x() - self.g.x()) / span))

    def move_to(self, d: QPointF):
        self.d = self.limit(d)
        self.canvas.update()

    def limit(self, d: QPointF) -> QPointF:
        """The nearest allowed place for the held point: the paper doesn't stretch or tear from the spine."""
        return constrain(d, self.g, QPointF(self.spine, self.rect.top()), QPointF(self.spine, self.rect.bottom()))

    def anchors(self):
        """Where the sheet is bound: the spine's top and bottom corners."""
        return QPointF(self.spine, self.rect.top()), QPointF(self.spine, self.rect.bottom())

    def geom(self, d: QPointF | None = None):
        return geometry(self.g, self.d if d is None else d, self.rect.width(), self.r0, self.anchors())

    def back_outline(self):
        """The turned-over part lying flat (widget coordinates) – an empty polygon before the paper lifts."""
        from PySide6.QtGui import QPolygonF
        e, a, r, dist = self.geom()
        if dist < 0.5:
            return QPolygonF()
        wf = frame(self.g, e)
        inv, _ok = wf.inverted()
        to_frame = QTransform.fromTranslate(self.rect.x(), self.rect.y()) * inv
        sb = QTransform(-1, 0, 0, 1, 2 * a + math.pi * r, 0)
        back = (to_frame * sb).map(_rect_poly(self.rect.width(), self.rect.height()))
        half = QPolygonF(QRectF(-BIG, -BIG, BIG + a, 2 * BIG))
        return wf.map(back.intersected(half))

    # ---- settling / playing
    def settle(self, to_end: bool, ms: int, done_cb=None, arc: float = 0.0):
        """Animate the held point to the turned-over place (`to_end`) or back to the edge."""
        self.done_cb = done_cb
        self.heading = "after" if to_end else "before"     # where it is going (read if the turn is cut short)
        start = QPointF(self.d)
        target = QPointF(self.end) if to_end else QPointF(self.g)
        if self.anim is not None:
            self.anim.stop()
        self.anim = QVariantAnimation(self.canvas)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setDuration(max(60, ms))
        self.anim.setEasingCurve(QEasingCurve.InOutSine if arc else QEasingCurve.OutCubic)

        def step(v):
            v = float(v)
            x = start.x() + (target.x() - start.x()) * v
            y = start.y() + (target.y() - start.y()) * v - arc * math.sin(math.pi * v)
            self.d = self.limit(QPointF(x, y)) if arc else QPointF(x, y)
            self.canvas.update()

        def fin():
            self.d = QPointF(target)
            self.result = "after" if to_end else "before"
            if self.done_cb:
                self.done_cb(self)
        self.anim.valueChanged.connect(step)
        self.anim.finished.connect(fin)
        self.anim.start()

    def finish_now(self):
        """Jump to wherever it was going (a new turn was asked for meanwhile)."""
        if self.anim is not None and self.anim.state() == QVariantAnimation.Running:
            self.anim.setCurrentTime(self.anim.duration())

    # ---- painting
    def _decorated(self, pm, side: str, decorate):
        cache = self.__dict__.setdefault("_deco", {})
        key = (pm.cacheKey(), side)
        if key not in cache:
            cache[key] = decorate(pm, side)
        return cache[key]

    def _paper_back(self, front_pm, paper: str):
        key = (front_pm.cacheKey(), paper)
        if getattr(self, "_back_key", None) != key:
            self._back_key, self._back_pm = key, _paper_back_impl(front_pm, paper)
        return self._back_pm

    def paint(self, p: QPainter, draw_under, paper: str, decorate=None):
        """`draw_under()` paints what lies beneath (the revealed page and the left page / book). `decorate(pixmap,
        side)` (optional, two-page view) returns a copy of a page picture with the book's own marks painted into it –
        the paper's curve into the spine; side "right" for the turning page's front, "left" for its back. Painted into
        the picture (Phase 49c), they bend and move with the paper: nothing is drawn across the sheet separately."""
        draw_under()
        e, a, r, dist = self.geom()
        front_pm = self.canvas.pixmap(self.front, self.canvas.r.zoom)
        if decorate is not None and self.left is not None:     # (a closed book's cover has no spine curve – 52)
            front_pm = self._decorated(front_pm, "right", decorate)
        if dist < 0.5:
            p.drawPixmap(self.rect.topLeft(), front_pm)
            return
        wf = frame(self.g, e)
        inv, _ok = wf.inverted()
        to_frame = QTransform.fromTranslate(self.rect.x(), self.rect.y()) * inv     # page-local → frame
        w, h = self.rect.width(), self.rect.height()
        page_poly = _rect_poly(w, h)
        if self.back is not None:
            back_pm = self.canvas.pixmap(self.back, self.canvas.r.zoom)
            if decorate is not None and isinstance(self.back, int) and self.under is not None:
                back_pm = self._decorated(back_pm, "left", decorate)
        else:
            back_pm = self._paper_back(front_pm, paper)
        mirror = QTransform(-1, 0, 0, 1, w, 0)        # the back of the sheet: its page read the other way round
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setRenderHint(QPainter.Antialiasing)

        def clip(x0, x1, poly=None, overlap=0.8):
            """Clip to the band x0..x1 of the frame (and to a polygon given in frame coordinates)."""
            p.setClipping(False)
            p.setTransform(wf)
            p.setClipRect(QRectF(min(x0, x1) - overlap / 2, -BIG, abs(x1 - x0) + overlap, 2 * BIG))
            if poly is not None:
                path = QPainterPath()
                path.addPolygon(poly)
                p.setClipPath(path, Qt.IntersectClip)

        def fill(color_or_grad, x0, x1):
            p.fillRect(QRectF(min(x0, x1) - 1, y_lo, abs(x1 - x0) + 2, y_hi - y_lo), color_or_grad)

        # 1) the flat part of the turning page
        flat_poly = to_frame.map(page_poly)
        span = flat_poly.boundingRect()                 # (fills are kept to the page's height: filling the clipped
        y_lo, y_hi = span.top() - w - 4, span.bottom() + w + 4    #  "infinite" bands cost time on every frame)
        clip(-BIG, a + 1.2, flat_poly, overlap=0.0)      # a pixel under the curl's foot: no seam there
        p.setTransform(to_frame * wf)
        p.drawPixmap(0, 0, front_pm)
        # 2) the shadow the lifted paper throws on the page beneath (only on that page – never on the sheet)
        sw = max(12.0, r * 1.5)
        lifted = min(1.0, r / max(1.0, self.r0 * 0.5))   # (a page lying down throws no shadow)
        clip(a + r * 0.6, a + r + sw, flat_poly)
        g = QLinearGradient(a + r * 0.6, 0, a + r + sw, 0)
        g.setColorAt(0.0, QColor(0, 0, 0, int(55 * lifted)))
        g.setColorAt(0.35, QColor(0, 0, 0, int(24 * lifted)))
        g.setColorAt(1.0, QColor(0, 0, 0, 0))
        fill(g, a + r * 0.6, a + r + sw)

        sb = QTransform(-1, 0, 0, 1, 2 * a + math.pi * r, 0)          # x → 2a + πR − x (the flat back)

        # 3) the curl: strips round the cylinder, from the fold up and over. Phase 49c: the bend is shaded again –
        #    without it the fold reads as a cut and the sheet seems to slide off the spine – but as ONE smooth
        #    gradient over the whole curl, laid on once after all its pictures, clipped to the outline of the curl
        #    (never strip by strip): no steps between strips, no gaps and no doubled seams, so no lines.
        #    Strip edges are not smoothed (smoothed edges leave hairline seams); neighbouring pictures overlap a
        #    little and show the same picture there.
        p.setRenderHint(QPainter.Antialiasing, False)
        if r > 0.3:
            n = max(STRIPS, min(48, int(math.pi * r / 5)))
            strips = []
            for i in range(n):
                t0 = math.pi * r * i / n
                t1 = math.pi * r * (i + 1) / n
                p0 = a + r * math.sin(t0 / r)
                p1 = a + r * math.sin(t1 / r)
                if abs(p1 - p0) < 0.05:
                    continue
                k = (p1 - p0) / (t1 - t0)
                st = QTransform(k, 0, 0, 1, p0 - k * (a + t0), 0)    # source x ∈ [a+t0, a+t1] → [p0, p1]
                strips.append((p0, p1, st, (t0 + t1) / (2 * r) > math.pi / 2))
            for facing_back in (False, True):              # the part going up first; the part coming over covers it
                part = [x for x in strips if x[3] == facing_back]
                for p0, p1, st, _b in part:
                    clip(p0, p1, (to_frame * st).map(page_poly), overlap=1.6)
                    if facing_back:
                        p.setTransform(mirror * to_frame * st * wf)
                        p.drawPixmap(0, 0, back_pm)
                    else:
                        p.setTransform(to_frame * st * wf)
                        p.drawPixmap(0, 0, front_pm)
                if not part:
                    continue
                # the shade: once, over the outline of this whole side of the curl (its strips' pieces, each a
                # little wider than its band, all in one path – so there is no gap and nothing shaded twice)
                outline = QPainterPath()
                outline.setFillRule(Qt.WindingFill)
                for p0, p1, st, _b in part:
                    lo, hi = min(p0, p1), max(p0, p1)
                    band = QPolygonF(QRectF(lo - 0.75, -BIG, hi - lo + 1.5, 2 * BIG))
                    outline.addPolygon((to_frame * st).map(page_poly).intersected(band))
                p.setClipping(False)
                p.setTransform(wf)
                p.setClipPath(outline)
                dark, light = _bend_shading(a, r, facing_back, self.sheen)
                p.fillRect(QRectF(a - 2, y_lo, r + 4, y_hi - y_lo), dark)
                p.fillRect(QRectF(a - 2, y_lo, r + 4, y_hi - y_lo), light)

        p.setClipping(False)                           # (first: switching smoothing on under the curl's outline
        p.setRenderHint(QPainter.Antialiasing, True)   #  as clip would make Qt redraw that outline – 20 ms a frame)
        # 4) the flat back of the sheet, lying on top of the page
        back_poly = (to_frame * sb).map(page_poly)
        clip(-BIG, a + 1.2, back_poly, overlap=0.0)      # a pixel over the curl's edge: no light seam at the joint
        p.setTransform(mirror * to_frame * sb * wf)
        p.drawPixmap(0, 0, back_pm)
        if r > 0.3:                                    # the bend's shade fading out onto the flat back (it starts
            p.setTransform(wf)                         #  exactly where the curl's own shade ends: no edge)
            gw = max(10.0, r * 1.4)
            g2 = QLinearGradient(a, 0, a - gw, 0)
            g2.setColorAt(0.0, QColor(0, 0, 0, int(255 * BACK_EDGE)))
            g2.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(QRectF(a - gw, y_lo, gw + 6, y_hi - y_lo), g2)   # (past the clip's edge: softened once, not twice)
        p.restore()


BACK_EDGE = 0.09       # the shade where the curl meets the flat back (curl side and flat side match here)


def _bend_shading(a: float, r: float, facing_back: bool, sheen: float = 1.0):
    """Two gradients across the curl (frame x from a to a + R): its shade and its light, as smooth functions of
    the paper's angle φ there – the side going up (φ < 90°) darkens towards the top of the curl and has a soft sheen
    on its rising slope; the side coming over (φ > 90°) is lightly shaded, ending at BACK_EDGE where it meets the
    flat back. Kept gentle: the owner wants clean paper, the shade only has to show the bend. Phase 50: `sheen` – the
    paper: matte papers (offset, cream, recycled) hardly shine, coated glossy paper has a brighter, tighter sheen."""
    dark = QLinearGradient(a, 0, a + r, 0)
    light = QLinearGradient(a, 0, a + r, 0)
    steps = 16
    for i in range(steps + 1):
        u = i / steps                                   # position across the curl, 0 at its foot, 1 at its top
        phi = math.asin(min(1.0, u))
        if facing_back:
            phi = math.pi - phi
            d = BACK_EDGE + 0.10 * math.sin(phi)
            l_ = min(0.45, 0.10 * sheen * max(0.0, math.cos(phi - 2.2)) ** 10)
        else:
            d = 0.20 * math.sin(phi) ** 3
            l_ = min(0.45, 0.18 * sheen * max(0.0, math.cos(phi - 1.05)) ** 8)
        dark.setColorAt(u, QColor(0, 0, 0, int(255 * d)))
        light.setColorAt(u, QColor(255, 255, 255, int(255 * l_)))
    return dark, light


def _paper_back_impl(front_pm, paper: str):
    """The back of a single sheet: plain paper with its own print showing faintly through (seen from behind, so
    mirrored – the curl mirrors it once more when it shows a back). Opaque, so neighbouring strips can overlap."""
    from PySide6.QtGui import QPixmap
    dpr = front_pm.devicePixelRatio() or 1.0
    out = QPixmap(front_pm.size())
    out.setDevicePixelRatio(dpr)
    out.fill(QColor(paper))
    q = QPainter(out)
    q.setOpacity(0.18)
    q.setTransform(QTransform(-1, 0, 0, 1, front_pm.width() / dpr, 0))
    q.drawPixmap(0, 0, front_pm)
    q.end()
    return out


def _rect_poly(w: float, h: float):
    from PySide6.QtGui import QPolygonF
    return QPolygonF([QPointF(0, 0), QPointF(w, 0), QPointF(w, h), QPointF(0, h)])


class Slide:
    """The plain alternative: the new page slides in over the old one."""

    def __init__(self, canvas, *, before: int, after: int, direction: int):
        self.canvas, self.before, self.after, self.direction = canvas, before, after, direction
        self.t = 0.0
        self.result = None
        self.anim = QVariantAnimation(canvas)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setDuration(320)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._step)

    def _step(self, v):
        self.t = float(v)
        self.canvas.update()

    def finish_now(self):
        if self.anim.state() == QVariantAnimation.Running:
            self.anim.setCurrentTime(self.anim.duration())
