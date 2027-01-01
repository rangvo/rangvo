"""Generated clips for the video editor (Phase 54): titles, lower thirds, shapes, colour mattes and gradients –
painted with Qt at the size they are shown, with their own animation in and out. The compositor (udp/vcomp.py)
places the picture like any other clip, so a title can also be moved, sized, turned, faded and keyframed.

A clip's look is a small dict (`Clip.gen`) – the keys below with their defaults; anything missing takes the
default, so old projects keep working when keys are added.

Phase 78 – word by word: a title can light up the word being said (`word_style`: highlight, pop, karaoke, box,
one). The times come from `words` ([[start, end, word], …] from the clip's start – speech to text writes them,
udp/vauto.py); a title without them spreads its words evenly over the clip."""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter, QPainterPath,
                           QPen, QTransform)

ANIMS = {"none": "None", "fade": "Fade", "slide_up": "Slide up", "slide_down": "Slide down",
         "slide_left": "Slide in from the right", "slide_right": "Slide in from the left", "pop": "Pop (grow)",
         "wipe": "Wipe (reveal)", "typewriter": "Typewriter (letter by letter)"}
ANCHORS = {"tl": "Top left", "tc": "Top centre", "tr": "Top right", "cl": "Middle left", "cc": "Centre",
           "cr": "Middle right", "bl": "Bottom left", "bc": "Bottom centre", "br": "Bottom right"}
WORD_STYLES = {"none": "All the same", "highlight": "Light up the spoken word", "pop": "Pop the spoken word",
               "karaoke": "Fill as they are said (karaoke)", "box": "A box behind the spoken word",
               "one": "One word at a time"}
SHAPES = {"rect": "Rectangle", "rounded": "Rounded box", "ellipse": "Circle / ellipse", "line": "Line",
          "arrow": "Arrow"}

TITLE = {"text": "Your title", "text2": "", "layout": "title", "font": "", "size": 0.09, "bold": True,
         "italic": False, "color": "#ffffff", "outline": 0.0, "outline_color": "#000000", "shadow": True,
         "shadow_color": "#000000", "box": False, "box_color": "#000000", "box_opacity": 0.6, "accent": "#4f8cff",
         "align": "center", "anchor": "cc", "margin": 0.07, "safe": 0, "in": "fade", "in_dur": 0.5, "out": "fade",
         "out_dur": 0.5, "word_style": "none", "hl_color": "#ffd400", "words": []}
SHAPE = {"shape": "rounded", "w": 0.4, "h": 0.22, "fill": "#4f8cff", "fill_opacity": 1.0, "stroke": "#ffffff",
         "stroke_w": 0.0, "radius": 0.2, "in": "none", "in_dur": 0.4, "out": "none", "out_dur": 0.4}
COLOR = {"color": "#1e2a44", "color2": "", "angle": 90.0, "in": "none", "in_dur": 0.5, "out": "none",
         "out_dur": 0.5}
DEFAULTS = {"title": TITLE, "shape": SHAPE, "color": COLOR, "adjust": {}}   # (adjust: Phase 137 – nothing of its own)

# ready-made looks offered in the editor's Titles list: (key, label, kind, look)
PRESETS = [
    ("title", "Title", "title", {}),
    ("big", "Big bold title", "title", {"size": 0.14, "outline": 0.06, "shadow": True, "in": "pop", "out": "fade"}),
    ("lower_third", "Lower third (name and role)", "title",
     {"layout": "lower_third", "text": "Name Surname", "text2": "Role or place", "size": 0.06, "anchor": "bl",
      "align": "left", "box": True, "box_opacity": 0.75, "shadow": False, "in": "slide_right", "out": "fade"}),
    ("caption", "Caption (bottom, on a band)", "title",
     {"text": "Words on the screen", "size": 0.055, "bold": False, "anchor": "bc", "box": True, "box_opacity": 0.55,
      "shadow": False, "in": "fade", "out": "fade"}),
    ("typewriter", "Typewriter text", "title",
     {"text": "Typed letter by letter", "size": 0.07, "bold": False, "in": "typewriter", "in_dur": 1.5}),
    ("credits_line", "Top heading", "title", {"anchor": "tc", "size": 0.07, "in": "slide_down", "out": "fade"}),
    ("rounded", "Rounded box", "shape", {}),
    ("rect", "Rectangle", "shape", {"shape": "rect", "fill": "#000000", "fill_opacity": 0.5}),
    ("circle", "Circle", "shape", {"shape": "ellipse", "w": 0.25, "h": 0.25 * 16 / 9, "fill": "#e74c3c"}),
    ("line", "Line", "shape", {"shape": "line", "w": 0.5, "h": 0.0, "stroke": "#ffffff", "stroke_w": 0.008}),
    ("arrow", "Arrow", "shape", {"shape": "arrow", "w": 0.3, "h": 0.12, "fill": "#f1c40f"}),
    ("matte", "Colour matte", "color", {}),
    ("adjust", "Adjustment clip", "adjust", {}),
    ("gradient", "Gradient background", "color", {"color": "#3a1c71", "color2": "#ffaf7b", "angle": 135.0}),
]


def look(kind: str, gen: dict | None) -> dict:
    """The full look: defaults filled in."""
    out = dict(DEFAULTS[kind])
    out.update({k: v for k, v in (gen or {}).items() if k in out})
    return out


def preset(key: str) -> tuple[str, dict]:
    for k, _label, kind, g in PRESETS:
        if k == key:
            return kind, look(kind, g)
    raise KeyError(key)


def _phase(g: dict, t: float, dur: float) -> tuple[float, float]:
    """(progress of the animation in, of the animation out) – 1 = fully shown."""
    a = 1.0 if g.get("in", "none") == "none" else max(0.0, min(1.0, t / max(1e-3, float(g.get("in_dur", 0.5)))))
    b = 1.0 if g.get("out", "none") == "none" else \
        max(0.0, min(1.0, (dur - t) / max(1e-3, float(g.get("out_dur", 0.5)))))
    return a, b


def anim_key(kind: str, gen: dict, t: float, dur: float, fps: float):
    """None while the clip is fully shown (one picture serves every frame) – otherwise the frame number (a word
    caption: which word is lit, so a picture is made once per word)."""
    g = look(kind, gen)
    a, b = _phase(g, t, dur)
    if a < 1.0 or b < 1.0:
        return int(round(t * fps))
    if kind == "title" and g.get("word_style", "none") in WORD_STYLES and g.get("word_style") != "none":
        return ("word", active_word(g, t, dur))
    return None


def tokens(g: dict) -> list[tuple[int, int, str]]:
    """The words of the main text: (line, character position in the line, word)."""
    out = []
    for li, ln in enumerate(str(g.get("text", "")).split("\n")):
        for m in re.finditer(r"\S+", ln):
            out.append((li, m.start(), m.group()))
    return out


def word_times(g: dict, dur: float) -> list[tuple[float, float]]:
    """When each word of the text is said (from the clip's start): the `words` times when they match the text
    word for word, else spread over them by position, else even over the clip."""
    toks = tokens(g)
    n = len(toks)
    if not n:
        return []
    ws = []
    for w in g.get("words") or []:
        try:
            ws.append((float(w[0]), float(w[1])))
        except (TypeError, ValueError, IndexError):
            continue
    if len(ws) == n:
        return ws
    if ws:
        return [ws[min(len(ws) - 1, int(i * len(ws) / n))] for i in range(n)]
    step = max(1e-3, dur) / n
    return [(i * step, (i + 1) * step) for i in range(n)]


def active_word(g: dict, t: float, dur: float) -> int:
    """The index of the word being said at t (−1 before the first; the last stays lit after it ends)."""
    idx = -1
    for i, (a, _b) in enumerate(word_times(g, dur)):
        if t + 1e-6 >= a:
            idx = i
    return idx


def _smooth(u: float) -> float:
    return u * u * (3 - 2 * u)


def _colour(text: str, alpha: float = 1.0) -> QColor:
    c = QColor(text or "#000000")
    if not c.isValid():
        c = QColor("#000000")
    c.setAlphaF(max(0.0, min(1.0, c.alphaF() * alpha)))
    return c


def render(kind: str, gen: dict, width: int, height: int, t: float = 0.0, dur: float = 5.0) -> QImage:
    """The clip's picture at time t (from its start) as width × height with transparency."""
    width, height = max(2, int(width)), max(2, int(height))
    img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    if kind == "adjust":                                    # (the compositor works on what is under it)
        return img
    g = look(kind, gen)
    a, b = _phase(g, t, dur)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        _animate(p, g, a, b, width, height)
        if kind == "color":
            _paint_colour(p, g, width, height)
        elif kind == "shape":
            _paint_shape(p, g, width, height)
        else:
            _paint_title(p, g, width, height, a if g.get("in") == "typewriter" else 1.0, t, dur)
    finally:
        p.end()
    return img


def _animate(p: QPainter, g: dict, a: float, b: float, w: int, h: int):
    """Set the painter up for the animation in (a < 1) and out (b < 1)."""
    op = 1.0
    for which, u in (("in", a), ("out", b)):
        if u >= 1.0:
            continue
        kind = g.get(which, "none")
        e = _smooth(u)
        if kind == "fade" or (kind == "typewriter" and which == "out"):
            op *= e
        elif kind in ("slide_up", "slide_down", "slide_left", "slide_right"):
            d = (1 - e)
            sign = -1 if which == "out" else 1
            dx = {"slide_left": w * 0.25, "slide_right": -w * 0.25}.get(kind, 0.0) * d * sign
            dy = {"slide_up": h * 0.15, "slide_down": -h * 0.15}.get(kind, 0.0) * d * sign
            p.translate(dx, dy)
            op *= min(1.0, e * 1.5)
        elif kind == "pop":
            s = 0.6 + 0.4 * e + (0.06 * math.sin(e * math.pi) if which == "in" else 0.0)
            p.translate(w / 2, h / 2)
            p.scale(s, s)
            p.translate(-w / 2, -h / 2)
            op *= min(1.0, e * 2)
        elif kind == "wipe":
            p.setClipRect(QRectF(0, 0, w * e, h), Qt.IntersectClip)
    p.setOpacity(op)


def _paint_colour(p: QPainter, g: dict, w: int, h: int):
    c1 = _colour(g.get("color"))
    if g.get("color2"):
        ang = math.radians(float(g.get("angle", 90.0)))
        cx, cy, r = w / 2, h / 2, (abs(w * math.cos(ang)) + abs(h * math.sin(ang))) / 2
        grad = QLinearGradient(QPointF(cx - math.cos(ang) * r, cy - math.sin(ang) * r),
                               QPointF(cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        grad.setColorAt(0, c1)
        grad.setColorAt(1, _colour(g.get("color2")))
        p.fillRect(QRectF(0, 0, w, h), QBrush(grad))
    else:
        p.fillRect(QRectF(0, 0, w, h), c1)


def _paint_shape(p: QPainter, g: dict, w: int, h: int):
    sw, sh = float(g.get("w", 0.4)) * w, float(g.get("h", 0.2)) * h
    r = QRectF(w / 2 - sw / 2, h / 2 - sh / 2, sw, sh)
    stroke_w = float(g.get("stroke_w", 0.0)) * h
    pen = QPen(_colour(g.get("stroke")), stroke_w) if stroke_w > 0.3 else Qt.NoPen
    fill = _colour(g.get("fill"), float(g.get("fill_opacity", 1.0)))
    shape = g.get("shape", "rounded")
    if shape == "line":
        p.setPen(QPen(_colour(g.get("stroke") or g.get("fill")), max(1.0, stroke_w or 0.006 * h), Qt.SolidLine,
                      Qt.RoundCap))
        p.drawLine(QPointF(r.left(), r.center().y()), QPointF(r.right(), r.center().y()))
        return
    p.setPen(pen)
    p.setBrush(fill)
    if shape == "rect":
        p.drawRect(r)
    elif shape == "ellipse":
        p.drawEllipse(r)
    elif shape == "arrow":
        path = QPainterPath()
        head = min(r.width() * 0.4, r.height() * 1.2)
        y0, y1 = r.top() + r.height() * 0.3, r.bottom() - r.height() * 0.3
        path.moveTo(r.left(), y0)
        path.lineTo(r.right() - head, y0)
        path.lineTo(r.right() - head, r.top())
        path.lineTo(r.right(), r.center().y())
        path.lineTo(r.right() - head, r.bottom())
        path.lineTo(r.right() - head, y1)
        path.lineTo(r.left(), y1)
        path.closeSubpath()
        p.drawPath(path)
    else:
        rad = float(g.get("radius", 0.2)) * min(sw, sh) / 2
        p.drawRoundedRect(r, rad, rad)


def _font(g: dict, px: float, bold: bool) -> QFont:
    f = QFont(g.get("font") or QFont().family())
    f.setPixelSize(max(2, int(round(px))))
    f.setBold(bold)
    f.setItalic(bool(g.get("italic")))
    return f


def _paint_title(p: QPainter, g: dict, w: int, h: int, reveal: float, t: float = 0.0, dur: float = 5.0):
    style = g.get("word_style", "none")
    style = style if style in WORD_STYLES else "none"
    active, toks = -1, []
    if style != "none":
        toks = tokens(g)
        active = active_word(g, t, dur)
        reveal = 1.0
        if style == "one":                               # (only the word being said, alone)
            g = dict(g, text=toks[active][2] if 0 <= active < len(toks) else "", text2="")
            toks = tokens(g)
            active = 0 if toks else -1
            style = "highlight"
    size = max(2.0, float(g.get("size", 0.09)) * h)
    lower = g.get("layout") == "lower_third"
    f1 = _font(g, size, bool(g.get("bold", True)))
    f2 = _font(g, size * 0.62, False)
    m1, m2 = QFontMetricsF(f1), QFontMetricsF(f2)
    lines = [(ln, f1, m1) for ln in str(g.get("text", "")).split("\n")]
    if g.get("text2"):
        lines += [(ln, f2, m2) for ln in str(g.get("text2", "")).split("\n")]
    if not any(ln for ln, _f, _m in lines):
        return
    widths = [m.horizontalAdvance(ln) for ln, _f, m in lines]
    room = w * (1 - 2 * float(g.get("margin", 0.07))) / (1.12 if style == "pop" else 1.0)
    if toks and widths and max(widths) > room > 0:          # (Phase 78: a word caption shrinks to fit the frame)
        size *= room / max(widths)
        f1, f2 = _font(g, size, bool(g.get("bold", True))), _font(g, size * 0.62, False)
        m1, m2 = QFontMetricsF(f1), QFontMetricsF(f2)
        lines = [(ln, f1 if f is lines[0][1] else f2, m1 if f is lines[0][1] else m2) for ln, f, _m in lines]
        widths = [m.horizontalAdvance(ln) for ln, _f, m in lines]
    heights = [m.height() for _ln, _f, m in lines]
    bw, bh = max(widths), sum(heights)
    pad = size * 0.3 if (g.get("box") or lower) else 0.0
    bar = size * 0.14 if lower else 0.0
    full_w, full_h = bw + 2 * pad + bar, bh + 2 * pad
    margin = float(g.get("margin", 0.07))
    anchor = g.get("anchor", "cc") if g.get("anchor") in ANCHORS else "cc"
    x = {"l": margin * w, "c": (w - full_w) / 2, "r": w - margin * w - full_w}[anchor[1]]
    y = {"t": margin * h, "c": (h - full_h) / 2, "b": h - margin * h - full_h}[anchor[0]]
    if g.get("safe") and h > 1.5 * w:                     # 30 Dec 2026: captions stay clear of the apps' buttons and words
        from .vcaptions import SAFE
        y = max(SAFE["top"] * h, min(y, (1 - SAFE["bottom"]) * h - full_h))
    if g.get("box") or lower:
        p.setPen(Qt.NoPen)
        p.setBrush(_colour(g.get("box_color"), float(g.get("box_opacity", 0.6))))
        p.drawRoundedRect(QRectF(x, y, full_w, full_h), size * 0.12, size * 0.12)
        if lower:
            p.setBrush(_colour(g.get("accent")))
            p.drawRect(QRectF(x, y, bar, full_h))
    # the text as outlines (one path per line), revealed letter by letter for the typewriter
    total = sum(len(ln) for ln, _f, _m in lines)
    show = int(math.ceil(total * reveal - 1e-9)) if reveal < 1.0 else total
    paths = []
    word_paths = []                                       # Phase 78: (path, index) of each word of the main text
    cy = y + pad
    align = g.get("align", "center")
    n_main = len(str(g.get("text", "")).split("\n"))
    for li, ((ln, f, m), lw, lh) in enumerate(zip(lines, widths, heights)):
        part, show = ln[:max(0, show)], show - len(ln)
        if align == "left":
            lx = x + pad + bar
        elif align == "right":
            lx = x + full_w - pad - lw
        else:
            lx = x + bar + pad + (bw - lw) / 2
        path = QPainterPath()
        if toks and li < n_main:
            for k, (tl, pos, word) in enumerate(toks):
                if tl != li:
                    continue
                wp = QPainterPath()
                wp.addText(QPointF(lx + m.horizontalAdvance(ln[:pos]), cy + m.ascent()), f, word)
                word_paths.append((wp, k, QRectF(lx + m.horizontalAdvance(ln[:pos]), cy,
                                                 m.horizontalAdvance(word), lh)))
        elif part:
            path.addText(QPointF(lx, cy + m.ascent()), f, part)
        paths.append(path)
        cy += lh
    if word_paths:
        lit = _colour(g.get("hl_color") or "#ffd400")
        if style == "box":
            for _wp, k, r in word_paths:
                if k == active:
                    p.setPen(Qt.NoPen)
                    p.setBrush(lit)
                    grow = size * 0.12
                    p.drawRoundedRect(r.adjusted(-grow, 0, grow, 0), size * 0.15, size * 0.15)
        for wp, k, r in word_paths:
            if style == "pop" and k == active:
                c = r.center()
                tr = QTransform().translate(c.x(), c.y()).scale(1.12, 1.12).translate(-c.x(), -c.y())
                wp = tr.map(wp)
            paths.append((wp, (k == active) if style in ("highlight", "pop") else
                          (k <= active) if style == "karaoke" else False))
        paths = [(pa, False) if isinstance(pa, QPainterPath) else pa for pa in paths]
        _fill_paths(p, g, size, paths, lit)
        return
    if g.get("shadow"):
        off = size * 0.05
        p.save()
        p.translate(off, off)
        sh = _colour(g.get("shadow_color"), 0.55)
        for path in paths:
            p.fillPath(path, sh)
        p.restore()
    ow = float(g.get("outline", 0.0)) * size
    if ow > 0.2:
        pen = QPen(_colour(g.get("outline_color")), ow * 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        for path in paths:
            p.strokePath(path, pen)
    col = _colour(g.get("color"))
    for path in paths:
        p.fillPath(path, col)


def _fill_paths(p: QPainter, g: dict, size: float, paths: list, lit: QColor):
    """Shadow, outline and fill of (path, lit) pairs – the lit ones in the spoken-word colour (Phase 78)."""
    if g.get("shadow"):
        off = size * 0.05
        p.save()
        p.translate(off, off)
        sh = _colour(g.get("shadow_color"), 0.55)
        for path, _l in paths:
            p.fillPath(path, sh)
        p.restore()
    ow = float(g.get("outline", 0.0)) * size
    if ow > 0.2:
        pen = QPen(_colour(g.get("outline_color")), ow * 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        for path, _l in paths:
            p.strokePath(path, pen)
    col = _colour(g.get("color"))
    for path, on in paths:
        p.fillPath(path, lit if on else col)
