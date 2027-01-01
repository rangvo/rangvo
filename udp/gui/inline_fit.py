"""Phase 133A – the typing box looks like the page (the owner: "typed text doesn't grow beyond its box").

`fit_line()` gives every word in the box the font, size and stretch the page shows it in (scan_look) and puts it exactly where
it is printed: a word that wasn't changed is as wide as its ink, the gap before it as wide as on the page; a typed word looks
like the line's others. Measured with Qt's own metrics on this PC, so it holds with any screen scaling.
`Cover` is the page under the box without the words being typed – the paper itself, no box of colour."""
from __future__ import annotations

import difflib
import functools
import re

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainterPath, QPainterPathStroker, QPixmap, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextLayout

from .. import scan_look


def _font(family: str, px: float, dpi: float, bold: bool, stretch: int = 100) -> QFont:
    f = QFont(family)
    f.setPointSizeF(max(0.5, px * 72.0 / dpi))
    f.setHintingPreference(QFont.PreferNoHinting)            # (widths grow evenly with the zoom)
    f.setStyleStrategy(QFont.NoSubpixelAntialias)            # (31 Dec 2026: typed words had blue and red rims beside the printed ones)
    f.setBold(bold)
    f.setStretch(stretch)
    return f


@functools.lru_cache(4096)
def _ink(family: str, t: str, bold: bool, stretch: int = 100) -> tuple[float, float]:
    """(left edge, width) of the ink of a word, in ems – from the outlines Qt draws (its text box is rounded to whole pixels:
    two pixels a word, a line of ten words came out visibly short). At the stretch asked for: Qt takes another cut of the font
    (Arial Narrow for Arial) from some stretch on."""
    f = QFont(family)
    f.setStretch(stretch)
    f.setPixelSize(200)
    f.setHintingPreference(QFont.PreferNoHinting)
    f.setBold(bold)
    path = QPainterPath()
    path.addText(0, 0, f, t)
    r = path.boundingRect()
    return r.left() / 200, r.width() / 200


def true_width(f: QFont, px: float, text: str) -> QFont:
    """The font with its letters as wide as their size says: Qt may round a font to whole pixels – 9 pt text at 160 % came out
    3 % narrower than on the page."""
    t = max(text.split("\n"), key=len, default="")[:200]
    if not t.strip():
        t = "The quick brown fox jumps over the lazy dog"
    big = QFont(f)
    big.setPixelSize(200)
    want = QFontMetricsF(big).horizontalAdvance(t) * px / 200
    have = QFontMetricsF(f).horizontalAdvance(t)
    if want <= 0 or have <= 0 or abs(want / have - 1) < 0.002 or abs(want / have - 1) > 0.12:
        return f
    out = QFont(f)
    if any(ord(c) >= 0x0900 for c in t):                     # (spaced letters would break Bengali signs apart)
        out.setStretch(int(round(100 * want / have)))
    else:
        out.setLetterSpacing(QFont.AbsoluteSpacing, (want - have) / len(t))
    return out


def plan(ln: dict, look: dict, text: str, zoom: float, dpi: float, font_family, scale: float = 1.0,
         same: bool = True, bold=None) -> list[dict]:
    """What each word and gap of `text` is drawn in: [{"t", "font", "at" (start), "gap" …}]. `font_family(name, bold,
    script)` → (the Qt family of a font, its pdf_edit.FontChoice); name None: the app's own font of the script. `same`: the words keep the
    look of the page (False: another font, size or style was picked for the whole line)."""
    words = ln["words"]
    toks = re.findall(r"\s+|\S+", text)
    new = [t for t in toks if not t.isspace()]
    src = [None] * len(new)
    if same:
        for tag, i1, i2, j1, _j2 in difflib.SequenceMatcher(None, [w["t"] for w in words], new,
                                                            autojunk=False).get_opcodes():
            if tag == "equal":
                for n in range(i2 - i1):
                    src[j1 + n] = i1 + n
    near_b = bool(words) and sum(bool(w.get("b")) for w in words) * 2 > len(words)
    out, k, pos = [], -1, 0
    for t in toks:
        if t.isspace():
            out.append({"t": t, "pos": pos, "space": True})
            pos += len(t)
            continue
        k += 1
        s = src[k]
        w = words[s] if s is not None else None
        fam, size, sx, heavy, script = scan_look.for_word(look, t)
        b = bold if bold is not None else bool(w.get("b")) if w is not None else near_b
        if w is not None and w.get("k") == "txt":            # (typed earlier: as it was typed)
            fam, size, sx = w.get("f") or fam, float(w.get("s", size)), float(w.get("sx", sx))
        px = size * scale * zoom
        family, choice = font_family(fam, b, script)
        if w is not None:
            want = max(1.0, (w["x"][1] - w["x"][0]) * zoom) / px
        else:
            near = scan_look.ink_of(t, choice, b, shaped=script != "l")
            want = (near[2] - near[0]) * sx if near else 0.0
        st, best = 100, None
        for _ in range(5):
            left, wide = _ink(family, t, b, st)
            if not wide or not want:
                break
            if best is None or abs(wide - want) < best[0]:
                best = (abs(wide - want), st)
            to = int(round(min(220.0, max(45.0, st * want / wide))))
            if to == st:
                break
            st = to
        if best is not None:
            st = best[1]
            left, wide = _ink(family, t, b, st)
        f = _font(family, px, dpi, b, st)
        adv = QFontMetricsF(f).horizontalAdvance(t)
        left, wide = left * px, wide * px
        if not wide:
            wide = adv
        out.append({"t": t, "pos": pos, "space": False, "font": f, "left": left, "ink": wide, "adv": adv, "src": s, "b": b, "px": px,
                    "sx": sx, "choice": choice, "heavy": float(heavy) if b == near_b else 1.0})
        pos += len(t)
    return out


def _set_gaps(text: str, parts: list[dict]) -> float:
    """Make every gap as wide as it should be ("want"), measured in a line laid out like the box's (a space on its own is not
    as wide as one between two words). Returns the width of the whole line."""
    lay = QTextLayout(text)
    width = 0.0
    for _ in range(4):
        rs = []
        for p in parts:
            r = QTextLayout.FormatRange()
            r.start, r.length, r.format = p["pos"], len(p["t"]), p["fmt"]
            rs.append(r)
        lay.setFormats(rs)
        lay.beginLayout()
        line = lay.createLine()
        if not line.isValid():
            lay.endLayout()
            return 0.0
        line.setNumColumns(len(text) + 1)
        lay.endLayout()
        width, off = line.naturalTextWidth(), 0.0
        for n, p in enumerate(parts):
            if p["space"]:
                x0, x1 = line.cursorToX(p["pos"])[0], line.cursorToX(p["pos"] + len(p["t"]))[0]
                more = p["want"] - (x1 - x0)
                if p["air"] is not None:                     # (from ink to ink as it is really laid out: a stretched "|" isn't as wide
                    a, c = parts[n - 1], parts[n + 1]        #  as its font says)
                    more = p["air"] - (x1 + c["left"] - line.cursorToX(a["pos"])[0] - a["left"] - a["wide"])
                    more = max(more, 0.5 - (x1 - x0))
                off = max(off, abs(more))
                p["fmt"].setFontLetterSpacing(p["fmt"].fontLetterSpacing() + more / len(p["t"]))
            elif p.get("own") and len(p["t"]) <= 2 and not p["t"].isalnum():
                # (a "|" behind Bengali words is laid out in the Bengali font, twice as wide; its printed picture is what is seen)
                more = p["adv"] - line.cursorToX(p["pos"] + len(p["t"]))[0] + line.cursorToX(p["pos"])[0]
                if abs(more) > 0.05:
                    off = max(off, abs(more))
                    p["fmt"].setFontLetterSpacing(p["fmt"].fontLetterSpacing() + more / len(p["t"]))
        if off < 0.05:
            break
    return width


def plain(ed) -> None:
    """The box shows an ordinary text again: nothing of a scan's line is kept for it."""
    spell = getattr(ed, "_udp_spell", None)
    if spell is not None and spell.base:
        spell.base = []


def _apply(ed, parts: list[dict]) -> None:
    """Give the text its look – as a highlighter does, on the layout alone: so it is no step for Undo in the box. (31 Dec 2026: the
    spelling checker is such a highlighter, too, and took it all away again a moment later: small letters after zooming, uneven ones
    while typing. So it gets the look and sets it itself.)"""
    doc = ed.document()
    spell = getattr(ed, "_udp_spell", None)
    if spell is not None:
        spell.base = [(p["pos"], len(p["t"]), p["fmt"]) for p in parts]
        if spell.document() is not None:
            spell.rehighlight()
            return
    blk = doc.firstBlock()
    while blk.isValid():
        a, n, rs = blk.position(), blk.length() - 1, []
        for p in parts:
            x0, x1 = max(p["pos"], a) - a, min(p["pos"] + len(p["t"]), a + n) - a
            if x1 > x0:
                r = QTextLayout.FormatRange()
                r.start, r.length, r.format = x0, x1 - x0, p["fmt"]
                rs.append(r)
        blk.layout().setFormats(rs)
        doc.markContentsDirty(a, blk.length())
        blk = blk.next()


def fit_line(ed, ln: dict, look: dict, zoom: float, dpi: float, font_family, scale: float = 1.0, same: bool = True,
             bold=None, own: bool = False) -> dict:
    """Format the text of the typing box `ed`. Returns {"left": where the first ink starts inside it, "width": how wide the
    text is, "tail": the air behind its last letter, "same": no word was changed, "x": where the ink starts on the page (points)}.
    `own`: the words that weren't changed are shown with the page's own pixels (`printed`), so here they aren't drawn."""
    from .. import scan_edit
    text = ed.toPlainText()
    parts = plan(ln, look, text, zoom, dpi, font_family, scale, same, bold)
    words = ln["words"]
    gap = float(ln.get("gap") or 0.28 * float(ln["size"])) * scale * zoom
    base = font_family(look["l"][0], False, "l")[0]
    solid = [p for p in parts if not p["space"]]
    for n, p in enumerate(parts):
        fmt = p["fmt"] = QTextCharFormat()
        f = p.get("font") or _font(base, look["l"][1] * scale * zoom, dpi, False)
        if p["space"]:
            a = parts[n - 1] if n else None
            c = parts[n + 1] if n + 1 < len(parts) else None
            want = gap
            if a and c:
                p_ = c if c["src"] is None else a if a["src"] is None else None
                font = scan_look.space_of(a["t"], c["t"], p_["choice"], p_["b"], p_["px"] / zoom, p_["sx"]) if p_ is not None else 0.0
                want = scan_edit.space_between(words, a["src"], c["src"], a["t"], c["t"], gap / zoom, font) * zoom
            p["air"] = want if a and c else None
            if a:                                            # (a printed word is as wide as it is printed, its letters in the font may not be)
                own_w = own and a["src"] is not None
                a["wide"] = (words[a["src"]]["x"][1] - words[a["src"]]["x"][0]) * zoom if own_w else a["ink"]
            p["want"] = want
        else:
            fmt.setFontWeight(700 if p["b"] else 400)
        fmt.setFontFamilies([f.family()])
        fmt.setFontPointSize(f.pointSizeF())
        fmt.setFontStretch(f.stretch())
        fmt.setFontHintingPreference(QFont.PreferNoHinting)
        fmt.setFontStyleStrategy(QFont.NoSubpixelAntialias)
        fmt.setFontLetterSpacingType(QFont.AbsoluteSpacing)
        fmt.setFontLetterSpacing(0.0)
        if own and not p["space"] and p["src"] is not None:
            fmt.setForeground(QColor(0, 0, 0, 0))
            p["own"] = True
    total = _set_gaps(text, parts)
    _apply(ed, parts)
    first = solid[0] if solid else None
    if not parts:                                            # (nothing typed yet: the caret as tall as the letters)
        fmt = QTextCharFormat()
        fmt.setFontFamilies([base])
        fmt.setFontPointSize(max(0.5, look["l"][1] * scale * zoom * 72.0 / dpi))
        ed.setCurrentCharFormat(fmt)
    tail = solid[-1]["adv"] - solid[-1]["left"] - solid[-1]["ink"] if solid else 0.0
    return {"left": first["left"] if first else 0.0, "width": total, "tail": max(0.0, tail),
            "same": [p["src"] for p in solid] == list(range(len(words))),
            "x": words[0]["x"][0] if words else ln["rect"][0], "parts": parts}


def lifted(pix: QPixmap, at: QPoint, ln: dict, zoom: float, fine: float = 0.0) -> tuple | None:
    """31 Dec 2026: the page's picture `pix` (lying at `at`) taken apart for typing: (without the line, the line's own pixels, its ink
    alone), three pictures lying at `at`. None: it can't be (then `bare_page` covers the line)."""
    import numpy as np

    from .. import scan_edit
    try:
        img = pix.toImage().convertToFormat(QImage.Format_RGB888)
        arr = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
        got = scan_edit.lift(arr.reshape(img.height(), img.width(), 3).copy(), ln, zoom, at.x(), at.y(), fine)
    except Exception:  # noqa: BLE001 – (what a strange picture can't give is covered)
        return None
    if got is None:
        return None
    h, w = got[0].shape[:2]
    bare = np.ascontiguousarray(got[0])
    out = [QPixmap.fromImage(QImage(bare.data, w, h, w * 3, QImage.Format_RGB888).copy())]
    out += [QPixmap.fromImage(QImage(np.ascontiguousarray(a).data, w, h, w * 4, QImage.Format_RGBA8888).copy()) for a in got[1:]]
    return tuple(out)


def printed(ed, ln: dict, parts: list[dict], zoom: float, at: QPoint, pics: tuple) -> tuple[QPoint, QPixmap]:
    """31 Dec 2026 (the owner: the line jumps as soon as he types): the page without the line's writing, and on it every word that wasn't
    changed with its own printed pixels, moved to where it stands now. Only what was typed is drawn in a font. `pics`: `lifted`."""
    from PySide6.QtGui import QPainter
    out = QPixmap(pics[0])
    blk = ed.document().firstBlock()
    lay = blk.layout()
    if lay.lineCount() < 1:
        return at, out
    line = lay.lineAt(0)
    left = ed.x() + ed.document().documentLayout().blockBoundingRect(blk).left()
    words, size = ln["words"], float(ln["size"])
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    for q in parts:
        n = q.get("src")
        if q["space"] or n is None:
            continue
        x0, x1 = words[n]["x"]
        a = (x0 - words[n - 1]["x"][1]) / 2 if n else 0.3 * size
        b = (words[n + 1]["x"][0] - x1) / 2 if n + 1 < len(words) else 0.3 * size
        dx = left + line.cursorToX(q["pos"])[0] + q["left"] - x0 * zoom
        k0, k1 = round((x0 - max(0.0, a)) * zoom) - at.x(), round((x1 + max(0.0, b)) * zoom) - at.x()
        r = QRectF(k0, 0, k1 - k0, out.height())
        if abs(dx) < 1.0:                                    # (it stands where it is printed: pixel for pixel)
            p.drawPixmap(r, pics[1], r)
        else:
            p.drawPixmap(r.translated(dx, 0), pics[2], r)
    p.end()
    return at, out


def bent(ln: dict, text: str, zoom: float, font_family, scale: float = 1.0, same: bool = True, bold=None) -> QPainterPath:
    """Phase 133A: a text drawn along the curve of a line (scan_curve) – its outlines, in the canvas's pixels: seen while
    you type."""
    import numpy as np

    from .. import scan_curve
    flat, k = ln["flat"], ln["k"]
    look = flat.get("look") or {"l": ["Arial", flat["size"], 1.0, 1.0], "b": [1.1 * flat["size"], 1.0, 1.0],
                                "d": [1.1 * flat["size"], 1.0, 1.0]}
    big = 8.0                                                # (outlines at eight pixels for a point: exact whatever the zoom)
    parts = [p for p in plan(flat, look, text, big, 72.0, font_family, scale, same, bold) if not p["space"]]
    gap = float(flat.get("gap") or 0.28 * flat["size"]) * scale * big
    total = sum(p["ink"] for p in parts) + gap * max(0, len(parts) - 1)
    ws = flat["words"]
    mid = (ws[0]["x"][0] + ws[-1]["x"][1]) / 2 * big if ws else 0.0
    room = scan_curve._path_of(ln).length * k * big - 0.6 * flat["size"] * big
    f = min(1.0, max(0.72, room / max(1.0, total)))
    half = f * total / 2
    if f * total < room:
        mid = min(max(mid, half + 0.3 * flat["size"] * big), room + 0.3 * flat["size"] * big - half)
    out, x = QPainterPath(), 0.0
    out.setFillRule(Qt.WindingFill)
    for p in parts:
        one, font = QPainterPath(), QFont(p["font"])
        font.setPixelSize(max(1, round(p["px"])))            # (whatever the screen's scaling)
        one.addText(x - p["left"], 0, font, p["t"])
        more = (p["heavy"] - 1) * 0.085 * p["px"]            # (strokes as heavy as the printed ones)
        if more > 0.02 * p["px"]:
            pen = QPainterPathStroker()
            pen.setWidth(more)
            one = one.united(pen.createStroke(one))
        x += p["ink"] + gap
        if not one.elementCount():
            continue
        e = [one.elementAt(i) for i in range(one.elementCount())]
        xs = (np.array([q.x for q in e]) - total / 2) * f + mid
        at = scan_curve.bend_points(ln, xs / big, np.array([q.y for q in e]) / big + flat["base"]) * zoom
        i = 0
        while i < len(e):
            a = at[i]
            if e[i].isMoveTo():
                out.moveTo(*a)
            elif e[i].isLineTo():
                out.lineTo(*a)
            elif e[i].isCurveTo():
                out.cubicTo(*a, *at[i + 1], *at[i + 2])
                i += 2
            i += 1
    return out


def without_line(pix: QPixmap, at: QPoint, outline) -> tuple[QPoint, QPixmap] | None:
    """The page's picture round a curved text, its letters gone (`outline`: canvas points round them)."""
    import cv2
    import numpy as np

    from .. import scan_fill
    if pix is None:
        return None
    try:
        q = np.asarray(outline, np.float64) - (at.x(), at.y())
        x0, y0 = np.floor(q.min(0)).astype(int) - 30
        x1, y1 = np.ceil(q.max(0)).astype(int) + 30
        x0, y0, x1, y1 = max(0, int(x0)), max(0, int(y0)), min(pix.width(), int(x1)), min(pix.height(), int(y1))
        if x1 - x0 < 4 or y1 - y0 < 4:
            return None
        img = pix.copy(x0, y0, x1 - x0, y1 - y0).toImage().convertToFormat(QImage.Format_RGB888)
        arr = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
        arr = arr.reshape(img.height(), img.width(), 3).copy()
        area = np.zeros(arr.shape[:2], np.uint8)
        cv2.fillPoly(area, [np.round(q - (x0, y0)).astype(np.int32)], 1)
        done = np.ascontiguousarray(scan_fill.erase(arr, area, use_model=False))
        out = QImage(done.data, done.shape[1], done.shape[0], done.shape[1] * 3, QImage.Format_RGB888).copy()
        return QPoint(x0 + at.x(), y0 + at.y()), QPixmap.fromImage(out)
    except Exception:  # noqa: BLE001 – (no preview then; Apply works all the same)
        return None


def set_pitch(ed, px: float | None) -> None:
    """The distance from line to line in the box, in pixels (None: as the font has it)."""
    f = QTextBlockFormat()
    if px:
        f.setLineHeight(px, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
    else:
        f.setLineHeight(100, QTextBlockFormat.LineHeightTypes.SingleHeight.value)
    doc = ed.document()
    blk = doc.firstBlock()
    while blk.isValid():
        b = blk.blockFormat()
        if b.lineHeightType() != f.lineHeightType() and (px or b.lineHeightType() != 0) or \
                px and abs(b.lineHeight() - f.lineHeight()) > 0.01:
            break
        blk = blk.next()
    else:
        return

    def work(cur):
        cur.select(QTextCursor.Document)
        cur.mergeBlockFormat(f)

    doc.setUndoRedoEnabled(False)                            # (no step of its own; only when a box opens or the zoom changes)
    work(QTextCursor(doc))
    doc.setUndoRedoEnabled(True)


def baseline(ed) -> float:
    """How far below the top of the box its first line's letters stand."""
    doc = ed.document()
    blk = doc.firstBlock()
    top = doc.documentLayout().blockBoundingRect(blk).top()          # (lays it out)
    lay = blk.layout()
    if lay.lineCount() < 1:
        return QFontMetricsF(ed.font()).ascent()
    line = lay.lineAt(0)
    return top + line.y() + line.ascent()


def headroom(ed, need: float) -> int:
    """Air round the text so that nothing of its first line is cut off: with lines a fixed distance apart Qt starts the first
    one above the box when the font claims much room below (on the owner's Windows the upper half of the Bengali letters was
    gone). `need`: how far the letters reach above their baseline. The margin in pixels – on all four sides."""
    import math
    m = max(0, math.ceil(need - baseline(ed) + ed.document().documentMargin()))
    if m != ed.document().documentMargin():
        ed.document().setDocumentMargin(m)
    return m


def bare_page(pix: QPixmap, at: QPoint, areas: list[QRectF]) -> tuple[QPoint, QPixmap] | None:
    """The page's picture `pix` (lying at `at`) in the area of some boxes without the writing in them: (where, picture)."""
    import numpy as np

    from .. import scan_fill
    if pix is None or not areas:
        return None
    try:
        whole = areas[0]
        for a in areas[1:]:
            whole = whole.united(a)
        r = whole.translated(-at.x(), -at.y()).toAlignedRect()
        pad = max(12, int(0.8 * areas[0].height()))
        big = r.adjusted(-pad, -pad, pad, pad).intersected(pix.rect())
        if big.width() < 4 or big.height() < 4:
            return None
        img = pix.copy(big).toImage().convertToFormat(QImage.Format_RGB888)
        arr = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
        arr = arr.reshape(img.height(), img.width(), 3).copy()
        area = np.zeros(arr.shape[:2], np.uint8)
        for a in areas:
            q = a.translated(-at.x() - big.left(), -at.y() - big.top())
            area[max(0, int(q.top())):max(0, int(q.bottom()) + 1), max(0, int(q.left())):max(0, int(q.right()) + 1)] = 1
        done = np.ascontiguousarray(scan_fill.erase(arr, area, use_model=False))
        out = QImage(done.data, done.shape[1], done.shape[0], done.shape[1] * 3, QImage.Format_RGB888).copy()
        return QPoint(big.left() + at.x(), big.top() + at.y()), QPixmap.fromImage(out)
    except Exception:  # noqa: BLE001 – (then the box covers it with the paper's colour, as before)
        return None
