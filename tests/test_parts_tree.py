"""31 Dec 2026 – the parts of a scanned page with exact edges, in groups the app finds by itself, as a tree (the owner's letter:
the border broke, the lion took pieces of its ring along, the list said "Stamp, seal or emblem" again and again).

The pages are made here: the letter head of test_group_whole, a certificate (straight, tilted, pale), a stamp over text, a logo with a
photo, a page with nothing on it. Real clicks and keys on the page and in the list."""
import math
import os

import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw, ImageFilter
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit

from udp import page_objects as po
from udp import page_tree as pt
from udp import pdf_edit as pe

from .test_group_whole import LEFT, LION, PICTURE, RING, Bench, _emblem, _font
from .test_phase34 import app, pump  # noqa: F401
from .test_phase80 import page  # noqa: F401

WORDS = "The committee has looked at the plans for the new hall and agrees that the work can begin in spring".split()


# ------------------------------------------------------------------ the pages
def _scanned(img, sd=2.0, blur=0.5):
    a = np.asarray(img.filter(ImageFilter.GaussianBlur(blur))).astype(float)
    a += np.random.default_rng(1).normal(0, sd, (img.height, img.width, 3))
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def _lines(d, w, y, n, x=180, step=46):
    f = _font(30, False)
    for i in range(n):
        s = " ".join(WORDS[(i * 3 + k) % len(WORDS)] for k in range(13))
        d.text((x, y + i * step), s[:int((w - 2 * x) / 15.5)], font=f, fill=(30, 30, 32))


def _certificate():
    w, h = 2339, 1654
    img = Image.new("RGB", (w, h), (252, 248, 236))
    d = ImageDraw.Draw(img)
    green, gold, dark = (20, 92, 60), (178, 136, 60), (140, 100, 30)
    d.rectangle((60, 60, w - 60, h - 60), outline=gold, width=5)
    d.rectangle((78, 78, w - 78, h - 78), outline=green, width=22)
    d.rectangle((112, 112, w - 112, h - 112), outline=gold, width=3)
    for x in range(110, w - 100, 40):
        for y in (89, h - 89):
            d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(250, 240, 210))
    for y in range(110, h - 100, 40):
        for x in (89, w - 89):
            d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(250, 240, 210))
    d.text((w / 2, 300), "Certificate of Merit", font=_font(110), fill=green, anchor="mm")
    d.text((w / 2, 580), "Anita Example", font=_font(84), fill=(30, 30, 34), anchor="mm")
    d.line((700, 650, w - 700, 650), fill=gold, width=4)
    for i, t in enumerate(("has finished the course in bookkeeping with great care", "and may use the title of junior keeper of books")):
        d.text((w / 2, 730 + 62 * i), t, font=_font(42, False), fill=(50, 50, 50), anchor="mm")
    cx, cy = w // 2, 1180
    for s in (-1, 1):
        d.polygon([(cx + s * 20, cy + 90), (cx + s * 110, cy + 260), (cx + s * 62, cy + 245), (cx + s * 30, cy + 285), (cx - s * 30, cy + 110)],
                  fill=(150, 30, 40), outline=(90, 10, 20))
    d.polygon([(cx + (150 if k % 2 else 132) * math.cos(k * math.pi / 36), cy + (150 if k % 2 else 132) * math.sin(k * math.pi / 36))
               for k in range(72)], fill=(214, 170, 72), outline=dark)
    d.ellipse((cx - 112, cy - 112, cx + 112, cy + 112), outline=dark, width=4)
    return img


def _stamp_over_text():
    w, h = 1654, 2339
    img = Image.new("RGB", (w, h), (250, 250, 247))
    d = ImageDraw.Draw(img)
    d.text((180, 150), "Agreement about the hall", font=_font(52), fill=(20, 20, 22))
    _lines(d, w, 300, 34)
    st = Image.new("RGB", (w, h), (255, 255, 255))
    s, (cx, cy), ink = ImageDraw.Draw(st), (1150, 1500), (70, 60, 170)
    for r, b in ((190, 7), (176, 3), (118, 3)):
        s.ellipse((cx - r, cy - r, cx + r, cy + r), outline=ink, width=b)
    s.text((cx, cy - 10), "RECEIVED", font=_font(36), fill=ink, anchor="mm")
    s.text((cx, cy + 34), "12 MAR 2026", font=_font(24), fill=ink, anchor="mm")
    return Image.fromarray((np.asarray(img).astype(float) * np.asarray(st) / 255).astype(np.uint8))


def _logo_and_photo():
    img = Image.new("RGB", (1654, 2339), (255, 255, 255))
    d = ImageDraw.Draw(img)
    yy, xx = np.mgrid[0:420, 0:620]
    ph = np.stack([120 + 80 * np.sin(xx / 60.) + 40 * np.cos(yy / 33.), 130 + 70 * np.cos((xx + yy) / 80.), 90 + 60 * np.sin(yy / 50.)], -1)
    ph += np.random.default_rng(2).normal(0, 12, ph.shape)
    img.paste(Image.fromarray(ph.clip(0, 255).astype(np.uint8)), (850, 520))
    d.polygon([(180, 280), (260, 130), (340, 280)], fill=(220, 80, 30))
    d.ellipse((300, 150, 430, 280), fill=(20, 110, 170))
    d.text((460, 215), "NORTHWIND", font=_font(80), fill=(30, 40, 60), anchor="lm")
    _lines(d, 1654, 1020, 22)
    return img


def _open(img, folder):
    f = os.path.join(str(folder), "scan.png")
    img.save(f)
    d = fitz.open()
    p = d.new_page(width=img.width * 0.36, height=img.height * 0.36)
    p.insert_image(p.rect, filename=f)
    return d


def _tree(d) -> dict:
    """{(groups…, name): the thing}"""
    return {(*pt.path_of(d, o), pt.name_of(d, o)): o for o in po.scan_pictures(d, 0)}


def _box(o):
    return [v / 0.36 for v in o.rect]


@pytest.fixture(scope="module")
def head(tmp_path_factory):
    f = str(tmp_path_factory.mktemp("head") / "letter.png")
    a = np.asarray(_emblem()).astype(float) + np.random.default_rng(3).normal(0, 1.2, (2304, 1728, 3))
    Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).save(f)
    return f


# ------------------------------------------------------------------ what is found
def test_the_letter_head_comes_apart_in_named_groups_and_no_pixel_is_in_two_parts(head):
    d = _open(Image.open(head), os.path.dirname(head))
    got = _tree(d)
    assert set(got) == {("Emblem", PICTURE), ("Emblem", RING), ("Emblem", "Ribbon"), ("Emblem", "Left laurel"), ("Emblem", "Right laurel"),
                        ("Page border",), ("Gold line",)}
    whole = np.zeros((2304, 1728), int)
    for o in got.values():
        x0, y0, x1, y1 = o.thing.box
        whole[y0:y1, x0:x1] += o.thing.mask
    assert whole.max() == 1
    lion, ring = got[("Emblem", PICTURE)].thing, got[("Emblem", RING)].thing
    # the ring's circles (200, 188 and 140 round 864, 270) are the ring's, all that lies inside them is the lion's
    yy, xx = np.mgrid[lion.box[1]:lion.box[3], lion.box[0]:lion.box[2]]
    assert (np.hypot(xx - 864, yy - 270)[lion.mask] > 139).sum() == 0
    yy, xx = np.mgrid[ring.box[1]:ring.box[3], ring.box[0]:ring.box[2]]
    assert (np.hypot(xx - 864, yy - 270)[ring.mask] < 133).sum() == 0
    # taken out, the border is whole: every line runs from corner to corner, behind the seal too
    po.move_scan_picture(d, got[("Page border",)], got[("Page border",)].rect)
    it = next(i for i in pe.images(d, 0) if i.name == "Page border")
    pix = fitz.Pixmap(d, int(d.xref_get_key(it.xref, "SMask")[1].split()[0]))
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    ox, oy = round(it.rect[0] / 0.36), round(it.rect[1] / 0.36)
    full = np.zeros((2304, 1728), np.uint8)
    full[oy:oy + a.shape[0], ox:ox + a.shape[1]] = a
    for k in (71, 92, 113):                                                 # gold, the woven band, gold
        for side in (full[k - 2:k + 3, 120:1608], full[2303 - k - 2:2303 - k + 3, 120:1608],
                     full[120:2184, k - 2:k + 3].T, full[120:2184, 1727 - k - 2:1727 - k + 3].T):
            assert (side.max(axis=0) > 100).all(), (k, np.flatnonzero(side.max(axis=0) <= 100)[:8])


@pytest.mark.parametrize("how", ["straight", "tilted", "pale"])
def test_a_certificate_with_a_border(tmp_path, how):
    img = _certificate()
    if how == "tilted":
        img = img.rotate(1.6, Image.BICUBIC, fillcolor=(252, 250, 244))
    if how == "pale":
        img = Image.fromarray((235 - (255 - np.asarray(img).astype(float)) * 0.42).clip(0, 255).astype(np.uint8))
    d = _open(_scanned(img, 3.0 if how == "pale" else 2.0), tmp_path)
    got = _tree(d)
    border = [o for k, o in got.items() if k[-1] == "Page border"]
    assert len(border) == 1
    b = _box(border[0])
    assert b[0] < 66 and b[1] < 66 and b[2] > 2270 and b[3] > 1590
    seal = [o for o in got.values() if o is not border[0] and _box(o)[0] < 1169 < _box(o)[2] and _box(o)[1] > 900]
    assert 1 <= len(seal) <= 3
    r = fitz.Rect(_box(seal[0]))
    for o in seal[1:]:
        r |= fitz.Rect(_box(o))
    assert abs(r.x0 - 1019) < 25 and abs(r.y1 - 1465) < 25                  # with its two tails
    assert len(got) - len(seal) <= 5                                        # the border, the lines – no letter of the title


def test_a_round_stamp_over_text_a_logo_beside_a_photo_and_nothing_at_all(tmp_path):
    got = _tree(_open(_scanned(_stamp_over_text()), tmp_path))
    assert list(got) == [("Round blue stamp",)]
    assert max(abs(a - b) for a, b in zip(_box(got[("Round blue stamp",)]), (960, 1310, 1340, 1690))) < 6
    d = _open(_scanned(_logo_and_photo()), tmp_path)
    got = _tree(d)
    assert len({k[:1] for k in got}) == 2                                   # the logo (its shapes in one group), the photo – no text
    photo = max(got.values(), key=lambda o: fitz.Rect(o.rect).get_area())
    assert not po._exact(photo) and max(abs(a - b) for a, b in zip(_box(photo), (850, 520, 1470, 940))) < 8
    assert _tree(_open(_scanned(Image.new("RGB", (1654, 2339), (249, 248, 244))), tmp_path)) == {}
    img = Image.new("RGB", (1654, 2339), (250, 249, 246))
    _lines(ImageDraw.Draw(img), 1654, 200, 44)
    assert _tree(_open(_scanned(img), tmp_path)) == {}


# ------------------------------------------------------------------ the page and the list
class Tree(Bench):
    @property
    def rows(self):
        return self.ed.obj_list

    def row(self, name):
        return next(r for r in self.rows._all() if r.text() == name)

    def tree(self):
        out = []
        for r in self.rows._all():
            n, p = 0, r.parent()
            while p is not None:
                n, p = n + 1, p.parent()
            out.append("  " * n + r.text())
        return out

    def spot(self, name, col=0):
        r = self.row(name)
        self.rows.show_row(r)
        pump(self.app, 0.02)
        return self.rows.visualRect(self.rows.indexFromItem(r, col)).center()

    def press(self, name, col=0, mods=Qt.NoModifier):
        QTest.mouseClick(self.rows.viewport(), Qt.LeftButton, mods, self.spot(name, col))
        pump(self.app, 0.1)
        self.found()

    def picked(self):
        ed = self.ed
        return [pt.name_of(ed.session.doc, i) for i in (ed.multi or ([ed.sel] if ed.sel is not None else []))]


@pytest.fixture
def tree(app, page, head, monkeypatch):  # noqa: F811
    from udp.gui import pdf_page
    monkeypatch.setattr(pdf_page, "SEARCH_ASIDE", True)
    return Tree(app, page, head)


def test_one_click_takes_the_group_a_double_click_one_part_and_esc_goes_out(tree):
    b = tree
    assert b.tree()[:8] == ["Emblem", "  Ribbon", f"  {PICTURE}", f"  {RING}", "  Left laurel", "  Right laurel", "Page border", "Gold line"]
    b.click(*LION)
    assert len(b.picked()) == 5 and b.row("Emblem").isSelected() and not b.row(RING).isSelected()
    assert b.c.sel_path is not None and not b.c.overlays                    # one line round the group, no box for each part
    b.double(*LION)
    assert b.picked() == [PICTURE] and b.row(PICTURE).isSelected()
    b.click(*LEFT)                                                          # one is inside: the next click takes a part, too
    assert b.picked() == ["Left laurel"]
    b.key(Qt.Key_Escape)
    assert len(b.picked()) == 5
    b.key(Qt.Key_Escape)
    assert b.picked() == []
    b.press("Ribbon")
    assert b.picked() == ["Ribbon"]
    b.press("Emblem")
    assert len(b.picked()) == 5
    b.ed._select(None, apply=False)
    b.click(864, 1900)                                                      # empty paper
    assert b.picked() == []


def test_pointing_shows_the_exact_outline(tree):
    b = tree
    QTest.mouseMove(b.c, b.at(500, 92))
    b.until(lambda: b.c.hover_path is not None, 5)
    r = b.c.hover_path.boundingRect()
    assert abs(r.left() / b.k - 70) < 4 and abs(r.right() / b.k - 1658) < 4
    inside = QPointF(500 * b.k, 1500 * b.k)
    assert not b.c.hover_path.contains(inside)                              # a frame, not a filled box
    QTest.mouseMove(b.c, b.at(*LION))
    b.until(lambda: b.c.hover_path is not None and b.c.hover_path.boundingRect().width() / b.k < 1100, 5)
    assert not b.c.hover_path.contains(QPointF(400 * b.k, 100 * b.k))       # the emblem's own line, not its box
    still = b.screen()
    b.rows.itemEntered.emit(b.row(RING))
    assert b.c.point_path is not None and np.abs(b.screen() - still).max() > 60
    b.ed._row_pointed(None)
    assert b.c.point_path is None


def test_the_line_round_the_border_never_runs_over_the_seal(tree):
    """31 Dec, the owner: "the two lines of the border has gone over the logo" – that was the pointing line, not the page."""
    b = tree
    first = b.pix()
    ring = next(i for i in po.objects(b.ed.session.doc, 0) if pt.name_of(b.ed.session.doc, i) == RING).thing
    solid = np.zeros(first.shape[:2], bool)
    solid[ring.box[1]:ring.box[3], ring.box[0]:ring.box[2]] = ring.solid

    def on_seal():
        """How much of the line lies more than 3 pixels inside the seal."""
        import cv2
        core = cv2.erode(solid.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
        n = 0
        for q in b.c.hover_path.toSubpathPolygons():
            for s, e in zip(list(q), list(q)[1:]):
                for t in np.linspace(0, 1, max(2, int((abs(s.x() - e.x()) + abs(s.y() - e.y())) / b.k))):
                    x, y = (s.x() + (e.x() - s.x()) * t) / b.k, (s.y() + (e.y() - s.y()) * t) / b.k
                    n += bool(core[min(max(int(y), 0), core.shape[0] - 1), min(max(int(x), 0), core.shape[1] - 1)])
        return n

    def point():
        QTest.mouseMove(b.c, b.at(700, 1500))
        b.until(lambda: b.c.hover_path is None, 5)
        QTest.mouseMove(b.c, b.at(500, 92))
        b.until(lambda: b.c.hover_path is not None, 5)
    point()
    assert on_seal() == 0
    assert np.array_equal(b.pix(), first)                                   # pointing changes nothing on the page
    b.press("Emblem")                                                       # the seal away: the border shows whole, so does its line
    b.until(lambda: b.c.look is not None)
    b.drag(LION, (LION[0], LION[1] + 900))
    b.until(lambda: not b.c.waits)
    b.found()
    b.ed._select(None, apply=False)
    point()
    assert on_seal() > 100
    b.ed._undo()
    b.found()
    point()
    assert on_seal() == 0 and np.array_equal(b.pix(), first)


@pytest.mark.parametrize("name", [PICTURE, RING, "Ribbon", "Left laurel", "Page border", "Gold line"])
def test_each_part_moves_alone_and_undo_brings_every_pixel_back(tree, name):
    b = tree
    first = b.pix()
    b.press(name)
    assert b.picked() == [name]
    t = b.ed.sel.thing
    ys, xs = np.nonzero(t.mask)
    b.until(lambda: b.c.look is not None)
    for k in np.random.default_rng(4).permutation(len(ys)):
        at = int(xs[k] + t.box[0]), int(ys[k] + t.box[1])
        p = QPointF(b.at(*at))
        if b.ed._grab_ok(at[0] * b.k, at[1] * b.k) and not b.c._near_handle(p) and not b.c._on_turn(p):
            break
    b.drag(at, (at[0] + 40, at[1] + (300 if at[1] < 1500 else -300)))
    b.until(lambda: not b.c.waits)
    b.found()
    assert b.picked() == [name] and isinstance(b.ed.sel, pe.ImageItem)
    assert (np.abs(b.pix() - first).max(axis=2) > 30).sum() > 500
    assert b.tree()[:6] == ["Emblem", "  Ribbon", f"  {PICTURE}", f"  {RING}", "  Left laurel", "  Right laurel"]
    b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first)


def test_rename_hide_lock_and_rows_dragged_into_groups(tree, monkeypatch, tmp_path):
    b, first = tree, tree.pix()
    b.press(PICTURE)
    b.rows.setFocus()
    QTest.keyClick(b.rows, Qt.Key_F2)
    pump(b.app, 0.05)
    e = b.rows.viewport().findChild(QLineEdit)
    e.selectAll()
    QTest.keyClicks(e, "Lion")
    QTest.keyClick(e, Qt.Key_Return)
    pump(b.app, 0.1)
    b.found()
    assert "  Lion" in b.tree() and np.array_equal(b.pix(), first)
    QTest.mouseDClick(b.rows.viewport(), Qt.LeftButton, Qt.NoModifier, b.spot("Emblem"))      # a group, with a double-click
    pump(b.app, 0.05)
    e = b.rows.viewport().findChild(QLineEdit)
    e.selectAll()
    QTest.keyClicks(e, "Seal of the office")
    QTest.keyClick(e, Qt.Key_Return)
    pump(b.app, 0.1)
    b.found()
    assert b.tree()[:3] == ["Seal of the office", "  Ribbon", "  Lion"]
    b.press("Ribbon", 2)                                                    # its lock
    assert b.row("Ribbon").data(2, Qt.UserRole)
    b.press("Ribbon")
    assert not b.c.movable
    QTest.keyClick(b.c, Qt.Key_Delete)
    b.click(*LION)
    assert "  Ribbon" in b.tree() and "Ribbon" not in b.picked() and len(b.picked()) == 4
    b.press("Ribbon", 2)
    b.press("Ribbon", 1)                                                    # its eye
    assert b.row("Ribbon").data(1, Qt.UserRole) and (np.abs(b.pix() - first).max(axis=2) > 30).sum() > 5000
    d = fitz.open("pdf", b.ed.session.doc.tobytes())                        # hidden for every program that shows the file
    p = d[0].get_pixmap(matrix=fitz.Matrix(1 / b.k, 1 / b.k), alpha=False)
    assert np.array_equal(np.frombuffer(p.samples, np.uint8).reshape(p.height, p.width, 3).astype(int), b.pix())
    b.press("Ribbon", 1)
    assert (np.abs(b.pix() - first).max(axis=2) > 60).sum() < 400
    monkeypatch.setattr(QDropEvent, "source", lambda s: b.rows, raising=False)

    def drop(name, at):
        b.press(name)
        m = b.rows.model().mimeData([b.rows.indexFromItem(b.row(name), 0)])
        b.rows.dropEvent(QDropEvent(QPointF(at), Qt.MoveAction, m, Qt.LeftButton, Qt.NoModifier))
        pump(b.app, 0.1)
        b.found()
    drop("Left laurel", b.spot("Gold line"))                                # out of its group
    assert "Left laurel" in b.tree()
    b.ed._select(None, apply=False)
    b.click(*LEFT)
    assert b.picked() == ["Left laurel"]
    drop("Gold line", b.spot("Seal of the office") + QPoint(0, 5))          # into a group
    assert "  Gold line" in b.tree()
    names = b.tree()
    out = str(tmp_path / "saved.pdf")
    b.ed.session.save_as(out)                                               # and it is all there when the file is opened again
    d = fitz.open(out)
    things = [o for o in po.objects(d, 0) if pt.can(o)]
    assert {pt.name_of(d, o) for o in things} >= {"Lion", RING, "Ribbon", "Left laurel", "Gold line", "Page border"}
    lion = next(o for o in things if pt.name_of(d, o) == "Lion")
    assert pt.path_of(d, lion) == ("Seal of the office",)
    line = next(o for o in things if pt.name_of(d, o) == "Gold line")
    po.move(d, line, tuple(fitz.Rect(line.rect) + (0, 200, 0, 200)))        # (and a change after that forgets none of it)
    d2 = fitz.open("pdf", d.tobytes())
    assert {pt.name_of(d2, o) for o in po.objects(d2, 0) if pt.can(o)} >= {"Lion", RING, "Ribbon", "Left laurel", "Gold line"}
    d2.close()
    d.close()
    while b.ed.session._undo:
        b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first) and b.tree() != names and b.tree()[0] == "Emblem"


def test_a_copy_of_a_group_is_a_group_and_a_deleted_part_leaves_clean_paper(tree):
    b, first = tree, tree.pix()
    b.click(*LION)
    b.key(Qt.Key_D, Qt.ControlModifier)
    b.found()
    assert b.tree().count("Emblem") == 1 and "Emblem 2" in b.tree() and len(b.picked()) == 5
    b.ed._undo()
    b.found()
    b.press(PICTURE)
    b.key(Qt.Key_Delete)
    b.found()
    now = b.pix()
    yy, xx = np.mgrid[0:2304, 0:1728]
    r = np.hypot(xx - 864, yy - 270)
    room = now[(r < 132) & (yy < 380)]
    assert (np.abs(room - np.array((247, 244, 232))).max(axis=1) < 16).mean() > 0.999            # no hair of the lion stays
    line = now[(np.abs(r - 138) < 0.8) & (yy < 380)]
    assert (np.abs(line - np.array((32, 47, 86))).max(axis=1) < 60).mean() > 0.99                # and its ring isn't broken
    b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first)


def test_the_border_goes_and_the_seal_stays_where_it_is(tree):
    b, first = tree, tree.pix()
    b.press("Page border")
    b.key(Qt.Key_Delete)
    b.found()
    now = b.pix()
    yy, xx = np.mgrid[0:2304, 0:1728]
    seal = np.hypot(xx - 864, yy - 270) < 199
    assert (np.abs(now[seal] - first[seal]).max(axis=1) > 40).mean() < 0.002
    rest = np.concatenate([now[60:125, 100:640].reshape(-1, 3), now[600:1800, 60:125].reshape(-1, 3)])
    assert (np.abs(rest - np.array((247, 244, 232))).max(axis=1) < 16).mean() > 0.999
    b.ed._undo()
    b.found()
    assert np.array_equal(b.pix(), first)


# ------------------------------------------------------------------ which lies above which, soft colours, printed dots (31 Dec, later)
PAGE = (1000, 1400)


def _shapes(*rows, runs=False):
    """A page with plain shapes, the lowest first: (kind, box, colour) – smooth edges, the paper's own grain."""
    from PIL import Image, ImageDraw
    w, h = PAGE
    page_ = np.full((h, w, 3), (250, 247, 238), np.float32)
    for kind, box, colour in rows:
        m = Image.new("L", (2 * w, 2 * h), 0)
        d = ImageDraw.Draw(m)
        (d.ellipse if kind == "disc" else d.rectangle)([2 * v for v in box], fill=255)
        m = np.asarray(m.resize((w, h), Image.LANCZOS), np.float32)[..., None] / 255
        c = np.float32(colour)
        if runs:                                                            # (from its colour to a lighter one)
            t = np.clip((np.arange(w, dtype=np.float32) - box[0]) / (box[2] - box[0]), 0, 1)[None, :, None]
            c = c * (1 - t) + (0.45 * c + 0.55 * 235) * t
        page_ = page_ * (1 - m) + c * m
    return page_


def _scan(a, seed=0):
    return np.clip(a + np.random.default_rng(seed).normal(0, 2, a.shape), 0, 255).astype(np.uint8)


def _dots(a, cell):
    """The page as print: one ink's share of paper as round dots, two directions – as a scanner sees it."""
    import cv2
    b = cv2.resize(a, None, fx=3, fy=3, interpolation=cv2.INTER_LINEAR)
    y, x = np.mgrid[0:b.shape[0], 0:b.shape[1]].astype(np.float32)
    s = 2 * np.pi / (cell * 3)
    out = np.empty_like(b)
    for i, deg in enumerate((15, 45, 75)):
        t = np.deg2rad(deg)
        u, v = (x * np.cos(t) + y * np.sin(t)) * s, (y * np.cos(t) - x * np.sin(t)) * s
        bare = (250, 247, 238)[i]                                            # (nothing is printed on the bare paper)
        out[:, :, i] = np.where(1.02 * b[:, :, i] / bare > (np.cos(u) + np.cos(v)) / 4 + 0.5, bare, 30)
    return cv2.GaussianBlur(cv2.resize(out, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA), (0, 0), 0.55)


RED, BLUE, GOLD = (("card", (150, 400, 520, 640), (190, 50, 50)), ("card", (400, 520, 800, 760), (50, 80, 180)),
                   ("disc", (460, 440, 690, 670), (220, 170, 60)))


@pytest.mark.parametrize("runs", [False, True])
@pytest.mark.parametrize("pile", [(RED, BLUE), (BLUE, RED), (RED, BLUE, GOLD), (RED, GOLD, BLUE), (GOLD, RED)])
def test_the_app_sees_which_shape_lies_above_which(pile, runs):
    """The owner: "which one is above or below which one"."""
    from udp import scan_parts as sp
    a = _scan(_shapes(*pile, runs=runs))
    got = sp.find(a, [], False, [])
    names = {id(RED): "Red", id(BLUE): "Blue", id(GOLD): "Gold"}
    assert len(got) == len(pile)
    where = [(p[1][0] + 8, p[1][1] + 8) if p[0] == "card" else ((p[1][0] + p[1][2]) // 2, p[1][1] + 12) for p in pile]
    if pile == (RED, GOLD, BLUE) or pile == (BLUE, RED):
        where = [(160, 410) if p is RED else (790, 750) if p is BLUE else (600, 460) for p in pile]
    if pile == (GOLD, RED):
        where = [(660, 560), (160, 410)]
    order = [next(n for n, t in enumerate(got) if t.box[0] <= x < t.box[2] and t.box[1] <= y < t.box[3] and
                  t.mask[y - t.box[1], x - t.box[0]]) for x, y in where]
    assert order == sorted(order), [names[id(p)] for p in pile]
    # the topmost taken away: the others stand there whole, as if nothing had ever lain on them
    top = got[order[-1]]
    (_own, _alpha, _at), healed, b = sp.lift(a, sp.Frame(1, 0, 0), top)
    now = a.copy()
    now[b[1]:b[3], b[0]:b[2]] = healed
    if pile[-1] is not BLUE or pile[-2] is not GOLD:                        # (how far a disc goes on under a card is a guess)
        assert (np.abs(now.astype(int) - _shapes(*pile[:-1], runs=runs)).max(axis=2) > 60).sum() < 400


def test_shapes_side_by_side_and_a_card_with_a_disc_on_it_stay_one_thing():
    from udp import scan_parts as sp
    flag = [("card", (300, 400 + 80 * k, 700, 480 + 80 * k), c) for k, c in enumerate([(240, 150, 40), (60, 90, 190), (30, 130, 60)])]
    assert len(sp.find(_scan(_shapes(*flag)), [], False, [])) == 1
    assert len(sp.find(_scan(_shapes(RED, ("disc", (250, 450, 390, 590), GOLD[2]))), [], False, [])) == 1


def test_a_big_plain_card_leaves_paper_not_a_black_hole():
    from udp import scan_parts as sp
    a = _scan(_shapes(BLUE))
    (t,) = sp.find(a, [], False, [])
    _got, healed, _b = sp.lift(a, sp.Frame(1, 0, 0), t)
    assert np.abs(healed.astype(int) - (250, 247, 238)).max() < 20


@pytest.mark.parametrize("cell", [2.5, 4, 6])
def test_a_printed_picture_is_one_thing_not_a_thousand_dots(cell):
    from udp import scan_parts as sp
    clean = _shapes(("card", (120, 200, 500, 470), (30, 90, 160)), ("disc", (560, 700, 900, 1040), (190, 60, 50)), runs=True)
    assert sp._screen(_scan(clean)) == 0
    a = _scan(_dots(clean, cell))
    assert abs(sp._screen(a) - cell) < 0.12 * cell
    got = sp.find(a, [], False, [])
    assert len(got) == 2
    for t in got:
        _g, healed, b = sp.lift(a, sp.Frame(1, 0, 0), t)
        assert (np.abs(healed.astype(int) - (250, 247, 238)).max(axis=2) > 40).sum() < 30       # (no dot stays behind)


def test_the_row_above_lies_above(tree):
    b = tree
    doc = b.ed.session.doc
    z = {pt.name_of(doc, i): i.thing.z for i in po.objects(doc, 0) if po._exact(i)}
    rows = [t.strip() for t in b.tree()[1:4]]
    assert rows == ["Ribbon", PICTURE, RING] and z["Ribbon"] > z[PICTURE] > z[RING]


@pytest.fixture
def at_first(monkeypatch):
    """As on a new PC (the tests start with the list open)."""
    from udp import config
    from udp.gui import pdf_page
    monkeypatch.setattr(pdf_page, "LAYERS_SHOWN", False)
    monkeypatch.setattr(config, "save", lambda *_a: None)


def test_who_only_edits_text_sees_no_layers_and_no_flashing_outlines(at_first, app, page, head, monkeypatch):  # noqa: F811
    """The owner: "normal user will only open pdf tool to just edit the texts … groups in front of them … will seem complicated"."""
    from udp import config
    from udp.gui import pdf_page
    monkeypatch.setattr(pdf_page, "SEARCH_ASIDE", True)
    b = Bench(app, page, head)
    ed = b.ed
    assert not ed.obj_toggle.isChecked() and not ed.obj_list.isVisible() and ed.obj_toggle.isVisible()
    assert not b.c.overlays and b.c.hover is None and b.c.sel_path is None
    for x in range(200, 1500, 100):                                         # the pointer crosses the page on its way to a text
        QTest.mouseMove(b.c, b.at(x, 270))
        pump(app, 0.04)
        assert b.c.hover_path is None
    QTest.mouseMove(b.c, b.at(*LION))                                       # … and rests on the emblem: now it shows
    b.until(lambda: b.c.hover_path is not None, 3)
    b.click(*LION)
    assert len(ed.multi) == 5                                               # a click takes the whole emblem, as ever
    ed.obj_toggle.click()                                                   # who wants more opens the layers once …
    assert ed.obj_list.isVisible() and ed.s.pdf_layers_open
    assert not config.Settings().pdf_layers_open and config.Settings.from_dict({"pdf_objects_list": True}).pdf_layers_open is False
