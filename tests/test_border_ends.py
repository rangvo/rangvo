"""31 Dec 2026, piece 14 – the border of a scan ends where it really ends (the owner: "steps and a small hook beside the lion seal").

Measured in pixels on pages whose truth is known: the letter head of test_group_whole (its border ends on a circle of 208 round the seal),
sharpened like a scanner does it (a pale rim beside every stroke), faded and noisy, with one line that ends earlier, with a box; a
certificate, a round stamp over text, a logo beside a photo."""
import math

import cv2
import numpy as np
import pytest
from PIL import Image

from udp import edges
from udp import page_objects as po
from udp.gui import part_outline

from .test_group_whole import _emblem
from .test_parts_tree import _certificate, _logo_and_photo, _open, _scanned, _stamp_over_text, head, tree  # noqa: F401
from .test_phase34 import app  # noqa: F401
from .test_phase80 import page  # noqa: F401

CX, CY, GAP = 864 - 0.5, 270 - 0.5, 208.0                    # (centres of pixels; the paper disc under the seal)


@pytest.fixture(scope="module")
def plain():
    return np.asarray(_emblem()).astype(np.float32)


def _sharp(a, much=0.5):
    """What a scanner's sharpening does: a pale rim beside dark strokes."""
    return a + much * (a - cv2.GaussianBlur(a, (0, 0), 1.6))


def _noisy(a, sd, seed=3):
    return np.clip(a + np.random.default_rng(seed).normal(0, sd, a.shape), 0, 255).astype(np.uint8)


def _page(kind, a):
    if kind == "sharpened":
        return _noisy(_sharp(a), 1.2)
    if kind == "sharpened too much":                         # (the seal isn't taken apart any more: the border still ends right)
        return _noisy(_sharp(a, 0.9), 1.2)
    if kind == "faded":                                      # pale ink, soft, with the grain of old paper
        return _noisy(cv2.GaussianBlur(245 + 0.45 * (a - 245), (0, 0), 0.7), 1.6)
    if kind == "one line ends earlier":                      # the inner gold line, right of the seal: 5 pixels
        b = a.copy()
        x = int(CX + math.sqrt(GAP ** 2 - (113 - CY) ** 2))
        b[110:117, x - 4:x + 6] = a[106:109, 1200:1201].mean(axis=(0, 1))
        return _noisy(_sharp(b), 1.2)
    return _noisy(a, 1.2)


def _border(img, folder):
    d = _open(Image.fromarray(img), folder)
    got = [o for o in po.scan_pictures(d, 0) if po._exact(o)]
    b = next(o for o in got if o.thing.what == "border")
    return d, b, got


def _full(t, shape):
    m = np.zeros(shape, bool)
    x0, y0, x1, y1 = t.box
    m[y0:y1, x0:x1] = t.mask if t.solid is None else t.mask | t.solid
    return m


def _crossings(lines, y, k=0.36):
    """Where an outline crosses a row of pixels."""
    out = []
    for c, _hole in lines:
        p = c / k - 0.5
        q = np.roll(p, -1, axis=0)
        on = (p[:, 1] <= y) != (q[:, 1] <= y)
        out += (p[on, 0] + (y - p[on, 1]) * (q[on, 0] - p[on, 0]) / (q[on, 1] - p[on, 1])).tolist()
    return np.array(out)


ROWS = [("outer line", range(71, 73)), ("band", range(82, 103)), ("inner line", range(113, 115))]


@pytest.mark.parametrize("kind", ["plain", "sharpened", "sharpened too much", "faded", "one line ends earlier"])
def test_every_row_of_the_border_ends_within_half_a_pixel(kind, plain, tmp_path):
    d, b, _got = _border(_page(kind, plain), tmp_path)
    mask, lines = _full(b.thing, plain.shape[:2]), part_outline.of(d, b)
    cut, seen = [], []
    for name, rows in ROWS:
        for y in rows:
            half = math.sqrt(GAP ** 2 - (y - CY) ** 2)
            for way in (-1, 1):
                real = CX + way * half
                if kind == "one line ends earlier" and name == "inner line" and way == 1:
                    real = int(CX + math.sqrt(GAP ** 2 - (113 - CY) ** 2)) + 6 - 0.5
                xs = np.flatnonzero(mask[y, 500:864]) + 500 if way < 0 else np.flatnonzero(mask[y, 864:1230]) + 864
                lean = half / GAP if real == CX + way * half else 1.0        # (across the edge: up there it runs nearly level)
                cut.append(((xs.max() + 0.5 if way < 0 else xs.min() - 0.5) - real) * lean)
                seen.append(np.abs(_crossings(lines, y) - real).min() * lean)
    cut, seen = np.abs(cut), np.abs(seen)
    much = 1.0 if kind == "faded" else 0.75                  # (whole pixels: half a pixel, and the grain of the page)
    assert np.median(cut) <= 0.5 and cut.max() <= much, (kind, cut.round(2).tolist())
    assert np.median(seen) <= 0.3 and seen.max() <= 0.6, (kind, seen.round(2).tolist())


@pytest.mark.parametrize("kind", ["plain", "sharpened"])
def test_no_line_bridges_a_light_gap_and_straight_stays_straight(kind, plain, tmp_path):
    d, b, _got = _border(_page(kind, plain), tmp_path)
    lines = part_outline.of(d, b)
    for x in (450, 560, 1170, 1300):                         # beside the seal: six edges, each where the colour turns, none between
        p = [(c[:, ::-1], h) for c, h in lines]
        at = np.sort(_crossings(p, x))
        at = at[at < 200]
        assert len(at) == 6, (x, at)
        assert np.abs(at - (69.5, 72.5, 79.5, 104.0, 111.5, 114.5)).max() < 0.9, (x, at.round(2))
    # right up to the end nothing steps: the upper edge of the band is one straight piece
    top = [c / 0.36 - 0.5 for c, _h in lines]
    top = np.concatenate([c[(np.abs(c[:, 1] - 79.6) < 1.5) & (c[:, 0] > 300) & (c[:, 0] < 760)] for c in top])
    assert len(top) <= 6 and (not len(top) or np.ptp(top[:, 1]) < 0.35), top.round(2)


def test_the_pale_rim_is_never_taken_along(plain, tmp_path):
    a = _page("sharpened", plain)
    _d, _b, got = _border(a, tmp_path)
    paper = np.array((247, 244, 232), float)
    for o in got:
        t = o.thing
        if t.solid is not None and t.what not in ("border", "picture"):
            continue                                         # (the ring's and the ribbon's own paper)
        m = _full(t, a.shape[:2])
        lighter = m & (a.astype(float).min(axis=2) > paper.min() + 6) & (a.astype(float).mean(axis=2) > paper.mean() + 3)
        rim = lighter & (cv2.erode(m.astype(np.uint8), np.ones((3, 3), np.uint8)) == 0)
        assert rim.sum() <= 0.004 * m.sum() + 3, (t.name, int(rim.sum()), int(m.sum()))


def test_a_box_on_the_border_ends_it_on_a_straight_line():
    d = np.repeat(np.arange(80, 104, dtype=float), 1)
    rnd = np.random.default_rng(5)
    a, b, on = edges.slope(d, 500.3 + 0.02 * d + rnd.normal(0, 0.08, len(d)))
    assert on.all() and abs(a + b * 92 - 502.14) < 0.1
    # … a circle is only a circle where the points say so
    t = np.linspace(2.2, 2.7, 60)
    x, y, r, on = edges.circle(300 + 200 * np.cos(t), 100 + 200 * np.sin(t) + rnd.normal(0, 0.05, 60))
    assert abs(x - 300) < 3 and abs(y - 100) < 3 and abs(r - 200) < 4 and on.mean() > 0.95


def test_a_shape_is_taken_only_where_it_fits():
    yy, xx = np.mgrid[0:300, 0:300].astype(np.float32)
    disc = np.clip(100.5 - np.hypot(xx - 150.3, yy - 149.6), 0, 1)
    (c, hole), = edges.contour(disc)
    assert not hole and np.abs(np.hypot(c[:, 0] - 150.3, c[:, 1] - 149.6) - 100).max() < 0.15
    egg = np.clip((1 - np.hypot((xx - 150) / 100, (yy - 150) / 96)) * 98 + 0.5, 0, 1)       # nearly a circle, and none
    (c, _h), = edges.contour(egg)
    assert np.abs(np.hypot((c[:, 0] - 150) / 100, (c[:, 1] - 150) / 96) - 1).max() * 98 < 0.5
    box = np.zeros((200, 300), np.float32)
    box[50:150, 40:260] = 1
    (c, _h), = edges.contour(box)
    assert len(c) == 4 and np.abs(np.sort(c[:, 0]) - (39.5, 39.5, 259.5, 259.5)).max() < 0.1
    two = np.zeros((60, 200), np.float32)                    # two lines two pixels apart stay two
    two[20:24, 10:190] = two[26:30, 10:190] = 1
    assert len(edges.contour(two)) == 2


@pytest.mark.parametrize("which", ["certificate", "stamp", "logo"])
def test_other_pages_have_their_edges_where_they_are(which, tmp_path):
    img = {"certificate": _certificate, "stamp": _stamp_over_text, "logo": _logo_and_photo}[which]()
    d = _open(_scanned(img), tmp_path)
    got = [o for o in po.scan_pictures(d, 0) if po._exact(o)]
    if which == "certificate":
        lines = part_outline.of(d, next(o for o in got if o.thing.what == "border"))
        at = np.sort(_crossings(lines, 800))
        assert np.abs(at[:6] - (59.5, 64.5, 77.5, 99.5, 111.5, 114.5)).max() < 0.8, at.round(2)
        return
    if which == "stamp":
        lines, want = part_outline.of(d, max((o for o in got if o.thing.what == "stamp"), key=lambda o: o.thing.box[2] - o.thing.box[0])), 190.5
        c = max((c for c, h in lines if not h), key=lambda c: np.ptp(c[:, 0])) / 0.36 - 0.5
        off = np.abs(np.hypot(c[:, 0] - 1150, c[:, 1] - 1500) - want)
        assert np.percentile(off, 90) < 1.2, np.percentile(off, (50, 90, 100)).round(2)     # (letters under it touch its line)
        return
    o = next(o for o in got if o.thing.box[0] <= 302 and o.thing.box[2] >= 429 and o.thing.box[3] < 300)
    c = np.concatenate([c for c, h in part_outline.of(d, o) if not h]) / 0.36 - 0.5
    disc = c[(c[:, 0] > 372) & (c[:, 0] < 440)]
    assert len(disc) > 20 and np.abs(np.hypot(disc[:, 0] - 365, disc[:, 1] - 215) - 65.5).max() < 0.9


def test_a_real_pdf_drawing_is_read_not_traced(tmp_path):
    """A drawing in a PDF has its own points: nothing looks at pixels for it."""
    import pymupdf as fitz
    d = fitz.open()
    p = d.new_page(width=600, height=800)
    s = p.new_shape()
    s.draw_rect(fitz.Rect(20, 20, 580, 780))
    s.draw_circle((300, 120), 70)
    s.finish(color=(0, 0, 0.5), width=4)
    s.commit()
    f = str(tmp_path / "drawing.pdf")
    d.save(f)
    d = fitz.open(f)
    calls = []
    was = edges.strength
    edges.strength = lambda *a: calls.append(1) or was(*a)
    try:
        assert not [o for o in po.scan_pictures(d, 0) if isinstance(o, po.ScanPicture)]
    finally:
        edges.strength = was
    assert not calls


def _beside(first, lo, hi):
    """The paper round the seal between two distances from its middle, without the laurels and the ribbon."""
    yy, xx = np.mgrid[0:first.shape[0], 0:first.shape[1]]
    r = np.hypot(xx - CX, yy - CY)
    return (r > lo) & (r < hi) & (yy < 112)


def test_the_border_moved_away_leaves_no_scrap_and_no_dust_at_the_seal(tree):  # noqa: F811
    """31 Dec, seen in the real window: white crumbs where the moved band met the ring, dust along the ring where the band had been."""
    from PySide6.QtCore import Qt
    b, first = tree, tree.pix()
    paper = np.median(first[1500:1700, 500:900].reshape(-1, 3), axis=0)
    b.press("Page border")
    b.key(Qt.Key_Delete)
    b.found()
    now = b.pix()
    off = np.abs(now - paper).max(axis=2)
    bad = np.argwhere(_beside(first, 203, 330) & (off >= 16))
    assert not len(bad), (len(bad), bad[:6].tolist(), off[tuple(bad[0])])
    b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first)


def test_the_border_dragged_away_leaves_no_dot_beside_the_seal(tree):  # noqa: F811
    """31 Dec, the owner's letter: thirteen single dark dots where the tips of the band had been (dragging lifts the seal, too)."""
    b, first = tree, tree.pix()
    paper = np.median(first[1500:1700, 500:900].reshape(-1, 3), axis=0)
    b.press("Page border")
    b.until(lambda: b.c.look is not None)
    b.drag((300, 92), (300, 392))
    b.until(lambda: not b.c.waits)
    b.found()
    now = b.pix()
    bad = np.argwhere(_beside(first, 203, 330) & (np.abs(now - paper).max(axis=2) >= 16))
    assert not len(bad), (len(bad), bad[:6].tolist())
    b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first)


def test_the_seal_takes_its_light_ring_along(tree):  # noqa: F811
    """The gap round the seal is the seal's own: laid on the band somewhere else it is there again, clean and even."""
    b, first = tree, tree.pix()
    b.press("Emblem")
    b.until(lambda: b.c.look is not None)
    b.drag((864, 300), (1184, 300))
    b.until(lambda: not b.c.waits)
    b.found()
    now = b.pix()
    paper = np.median(first[1500:1700, 500:900].reshape(-1, 3), axis=0)
    yy, xx = np.mgrid[0:first.shape[0], 0:first.shape[1]]
    # (where it was let go: found by its own outer line)
    row = np.flatnonzero(np.abs(now[270] - np.array((30, 45, 80))).max(axis=1) < 45)
    mid = (row.min() + row.max()) / 2
    r = np.hypot(xx - mid, yy - CY)
    ring = (r > 203.5) & (r < 206) & (yy > 80) & (yy < 103)
    assert ring.sum() > 60 and np.abs(now[ring] - paper).max() < 24, np.abs(now[ring] - paper).max()
    old = (np.abs(xx - 864) < 60) & (yy > 83) & (yy < 86)            # the band runs through where the seal was, without a gap
    assert np.abs(now[old] - paper).max(axis=1).min() > 60
    # what the border shows beside the seal are the page's own pixels, its stars in the paper's colour, too: not one painted anew
    # (but for the three beside the old cut, where the drawn-on stretch meets them)
    far = np.hypot(xx - CX, yy - CY)
    own = (far > GAP + 5) & (r > GAP + 1.5) & (yy > 81) & (yy < 102) & (xx > 560) & (xx < 864)
    assert np.array_equal(now[own], first[own]), int((now[own] != first[own]).any(axis=1).sum())
    # nothing dark comes along beside its light ring, and its line runs round the seal, not round that ring
    dust = (r > GAP + 2) & (r < GAP + 16) & (yy > 125) & (yy < 180) & (np.abs(first - paper).max(axis=2) < 12)
    assert dust.sum() > 200 and np.abs(now[dust] - paper).max() < 16
    ring = next(i for i in po.objects(b.ed.session.doc, 0) if (getattr(i, "part", None) or "").startswith("ring "))
    c = np.concatenate([c for c, h in part_outline.of(b.ed.session.doc, ring) if not h]) / b.k - 0.5
    c = c[c[:, 1] < 180]
    assert len(c) > 10 and np.abs(np.hypot(c[:, 0] - mid, c[:, 1] - CY) - 201).max() < 2.5, np.hypot(c[:, 0] - mid, c[:, 1] - CY).round(1)[:9]
    b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first)
