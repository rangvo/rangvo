"""30 Dec 2026 – a group of parts of a scan stays whole (the owner's recording, 21:03: "the lion vanishes, Undo doesn't bring it
back, a square of the page goes along, the border is cut open"). Real clicks and drags on a made-up letter head: a seal that
stands on a woven border, a lion on the seal, two sprays of leaves, a ribbon."""
import math
import os
import time

import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from udp import page_objects as po
from udp import pdf_edit as pe

from .test_phase34 import app, pump  # noqa: F401
from .test_phase80 import page  # noqa: F401

FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")
PAPER, NAVY, RED, GOLD = (247, 244, 232), (32, 47, 86), (150, 50, 50), (184, 138, 74)
W = 1728                                             # the scan is this wide; places below are in its pixels
LION, SEAL, LEFT, RIGHT = (864, 300), (864, 73), (626, 280), (1106, 280)
PARTS = 5                                            # the lion, the ring, the ribbon and the two sprays
RING, PICTURE = "Seal ring", "Picture in the seal"


def _font(size, bold=True):
    return ImageFont.truetype(os.path.join(FONTS, "Inter-SemiBold.ttf" if bold else "Inter-Regular.ttf"), size)


def _emblem(S=2):
    W,H=1728,2304
    img=Image.new("RGB",(W*S,H*S),PAPER); d=ImageDraw.Draw(img)
    def s(*v): return tuple(x*S for x in v)
    # border: a woven band, navy and red pieces with small stars, thin gold lines
    for o,w,c in ((70,3,GOLD),(112,3,GOLD)): d.rectangle(s(o,o,W-o,H-o),outline=c,width=w*S)
    for i,x in enumerate(range(80,W-80,196)):
        c=RED if i%2==0 else NAVY
        for y0,y1 in ((80,104),(H-104,H-80)): d.rectangle(s(x,y0,min(x+196,W-80),y1),fill=c)
        for k in range(8):
            xx=x+12+24*k
            if xx<W-92:
                for yy in (92,H-92): d.ellipse(s(xx-3,yy-3,xx+3,yy+3),fill=PAPER)
    for i,y in enumerate(range(104,H-104,196)):
        c=RED if i%2==0 else NAVY
        for x0,x1 in ((80,104),(W-104,W-80)): d.rectangle(s(x0,y,x1,min(y+196,H-104)),fill=c)
    cx,cy,r=864,270,200
    # the seal lies ON the border: paper disc first
    d.ellipse(s(cx-r-8,cy-r-8,cx+r+8,cy+r+8),fill=PAPER)
    d.ellipse(s(cx-r,cy-r,cx+r,cy+r),outline=NAVY,width=6*S)
    d.ellipse(s(cx-r+12,cy-r+12,cx+r-12,cy+r-12),outline=NAVY,width=2*S)
    d.ellipse(s(cx-140,cy-140,cx+140,cy+140),outline=NAVY,width=4*S)
    text="OFFICE OF THE RESPECTED TEST PAGE"; f=_font(30*S); mid=164; tot=f.getlength(text)/S; a=-math.pi/2-tot/mid/2
    for ch in text:
        w=f.getlength(ch)/S; a2=a+w/mid/2
        g=Image.new("L",(70*S,70*S),0); ImageDraw.Draw(g).text((35*S,46*S),ch,font=f,fill=255,anchor="ms")
        g=g.rotate(-math.degrees(a2)-90,Image.BICUBIC)
        img.paste(Image.new("RGB",g.size,NAVY),(round((cx+mid*math.cos(a2)-35)*S),round((cy+mid*math.sin(a2)-35)*S)),g); a+=w/mid
    # the lion: a mane with points, a dark outline, a face, glasses
    pts=[(cx+(122+12*((k%2)*2-1))*math.cos(k*math.pi/24)*0.93, cy+5+(122+12*((k%2)*2-1))*math.sin(k*math.pi/24)) for k in range(48)]
    d.polygon([v*S for p in pts for v in p],fill=(176,104,34),outline=(38,24,14),width=4*S)
    d.ellipse(s(cx-78,cy-70,cx+78,cy+96),fill=(224,164,84),outline=(60,36,18),width=3*S)
    for q in (-40,40): d.rounded_rectangle(s(cx+q-32,cy-24,cx+q+32,cy+14),10*S,fill=(20,34,60))
    d.line(s(cx-20,cy-14,cx+20,cy-14),fill=(20,34,60),width=6*S)
    d.polygon(s(cx-18,cy+34,cx+18,cy+34,cx,cy+54),fill=(50,30,26))
    d.arc(s(cx-34,cy+40,cx+34,cy+80),20,160,fill=(50,30,26),width=4*S)
    # two sprays of leaves
    for side in (-1,1):
        for k in range(9):
            an=math.radians(150-14*k); x=cx+side*(-(262)*math.cos(an)*0+ (222+26*math.sin(k/8*math.pi))); y=cy+110-26*k
            leaf=Image.new("L",(60*S,60*S),0); ld=ImageDraw.Draw(leaf); ld.ellipse(s(8,22,52,38),fill=255)
            leaf=leaf.rotate(side*(40 if k%2 else -30),Image.BICUBIC)
            img.paste(Image.new("RGB",leaf.size,(150,112,56)),(round((x-30)*S),round((y-30)*S)),leaf)
        d.line([v*S for k in range(20) for v in (cx+side*(222+26*math.sin(k/19*math.pi)),cy+120-12*k)],fill=(110,80,40),width=4*S)
    # the ribbon over the seal's foot
    top=[(cx-430+860*k/60, cy+118+36*math.sin(k/60*math.pi)) for k in range(61)]
    bot=[(x,y+74) for x,y in reversed(top)]
    d.polygon([v*S for p in top+bot for v in p],fill=PAPER,outline=NAVY,width=4*S)
    for sx in (-1,1):
        e=cx+sx*430
        d.polygon(s(e,cy+118,e+sx*70,cy+100,e+sx*46,cy+140,e+sx*70,cy+176,e,cy+192),fill=(236,226,200),outline=NAVY,width=4*S)
    t="THE HONOURABLE OFFICE OF GOOD ADVICE"; f=_font(34*S); x=cx-f.getlength(t)/S/2
    for ch in t:
        w=f.getlength(ch)/S; k=(x+w/2-(cx-430))/860
        d.text(s(x+w/2,cy+118+36*math.sin(k*math.pi)+50),ch,font=f,fill=NAVY,anchor="ms"); x+=w
    # the text
    d.text(s(cx,560),"FROM THE DESK OF THE MOST BELOVED TESTER",font=_font(46*S),fill=NAVY,anchor="ms")
    d.line(s(270,590,W-270,590),fill=GOLD,width=3*S)
    for i,l in enumerate(["DIRECTORATE OF SELF DISCIPLINE AND COMPLAINTS","Department of Unannounced Visits to the House","Certified and approved by the committee today"]):
        d.text(s(cx,640+42*i),l,font=_font(30*S,False),fill=(40,40,44),anchor="ms")
    for i,l in enumerate(["To","My beloved assistant,","the committee met on Monday to look at the plans for the hall,","and everyone agreed that the roof needs some work before the","winter. Please send your share to the office by the tenth."]):
        d.text(s(270,900+70*i),l,font=_font(40*S,False),fill=(24,24,26))
    return img.resize((W,H),Image.LANCZOS)

@pytest.fixture(scope="module")
def letter(tmp_path_factory):
    f = str(tmp_path_factory.mktemp("letter") / "letter.png")
    a = np.asarray(_emblem()).astype(float) + np.random.default_rng(3).normal(0, 1.2, (2304, 1728, 3))
    Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).save(f)
    return f


class Bench:
    """The editor with the letter open, used with the mouse; places are in the scan's pixels."""

    def __init__(self, app, page, path, zoom=0.6):  # noqa: F811
        self.app = app
        self.ed = page.show_tool("edit")
        self.ed.open_path(path)
        self.until(lambda: self.ed.session is not None)
        v = self.ed.view.zoom
        if v.findData(zoom) < 0:
            v.addItem(f"{zoom:.0%}", zoom)
        v.setCurrentIndex(v.findData(zoom))
        self.k = self.ed.session.doc[0].rect.width / W
        pump(app, 0.1)
        self.found()

    @property
    def c(self):
        return self.ed.view.canvas

    def until(self, ok, secs=60):
        end = time.time() + secs
        while not ok() and time.time() < end:
            pump(self.app, 0.03)
        assert ok()

    def found(self):
        pump(self.app, 0.1)
        self.until(lambda: not po.searching(self.ed.session.doc, 0))
        pump(self.app, 0.05)

    def ready(self):
        """The things are cut out (what takes a moment in the background)."""
        self.until(lambda: self.c.look is not None)

    def at(self, x, y):
        q = self.c.disp(fitz.Rect(x * self.k, y * self.k, x * self.k + 0.1, y * self.k + 0.1))
        return QPoint(round(q.x()), round(q.y()))

    def click(self, x, y, mods=Qt.NoModifier):
        self.c._let_go = None
        QTest.mouseClick(self.c, Qt.LeftButton, mods, self.at(x, y))
        pump(self.app, 0.02)

    def drag(self, a, b, mods=Qt.NoModifier, seen=None):
        self.c._let_go = None
        a, b = self.at(*a), self.at(*b)
        QTest.mousePress(self.c, Qt.LeftButton, mods, a)
        for i in range(1, 7):
            QTest.mouseMove(self.c, a + (b - a) * (i / 6))
            self.app.processEvents()
        if seen is not None:
            seen.append(self.screen())
        t = time.perf_counter()
        QTest.mouseRelease(self.c, Qt.LeftButton, mods, b)
        return time.perf_counter() - t

    def key(self, key, mods=Qt.NoModifier):
        QTest.keyClick(self.c, key, mods)
        pump(self.app, 0.02)

    def screen(self):
        return _px(self.c.grab().toImage())

    def pix(self):
        """The page itself, one pixel for each of the scan's."""
        p = self.ed.session.doc[0].get_pixmap(matrix=fitz.Matrix(1 / self.k, 1 / self.k), alpha=False)
        return np.frombuffer(p.samples, np.uint8).reshape(p.height, p.width, 3).astype(int)

    def double(self, x, y):
        self.c._let_go = None
        QTest.mouseDClick(self.c, Qt.LeftButton, Qt.NoModifier, self.at(x, y))
        pump(self.app, 0.02)

    def emblem(self, on=LION):
        """The whole emblem. (31 Dec 2026: the app knows by itself what belongs together – before, its four parts were picked one
        after the other and grouped by hand; the ribbon is a part of its own now and goes along, so there are five.)"""
        self.click(*on)
        assert len(self.ed.multi) == PARTS and self.ed._is_group(), [po.label(i) for i in self.ed.multi]

    def place(self):
        """The upper left corner of the seal, in the scan's pixels."""
        return min((i.rect[0] / self.k, i.rect[1] / self.k) for i in self.ed.multi)


def _px(img):
    from PySide6.QtGui import QImage
    img = img.convertToFormat(QImage.Format_RGB888)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
    return a.reshape(img.height(), img.width(), 3).astype(int)


def _best(now, was, at, want, reach=4):
    """How well the piece `was` is found in `now` near `want` (the mouse stands on whole screen pixels): the mean difference and
    the share of pixels that are clearly different (a little soft: a move by half a pixel is no other picture)."""
    import cv2
    h, w = was.shape[:2]
    now, was = (cv2.blur(v.astype(np.float32), (5, 5)) for v in (now, was))
    got = []
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            x, y = at[0] + want[0] + dx, at[1] + want[1] + dy
            d = np.abs(now[y:y + h, x:x + w] - was).max(axis=2)
            got.append(((d[4:-4, 4:-4] > 50).mean(), d.mean()))
    return min(got)


@pytest.fixture
def bench(app, page, letter, monkeypatch):  # noqa: F811
    from udp.gui import pdf_page
    monkeypatch.setattr(pdf_page, "SEARCH_ASIDE", True)
    return Bench(app, page, letter)


INSIDE = (690, 100, 1040, 460)                       # the seal with the lion, without the border beside it


@pytest.mark.parametrize("on", [LION, SEAL, LEFT])
def test_a_moved_group_is_the_same_picture_and_undo_brings_every_step_back(bench, on):
    b, (x0, y0, x1, y1) = bench, INSIDE
    first = b.pix()
    b.emblem(on)
    b.ready()
    states = [first]
    for way in (((864, 300), (884, 1500)), ((884, 1500), (700, 1700)), ((700, 1700), (864, 300))):
        b.drag(*way)
        b.found()
        assert len(b.ed.multi) == PARTS and b.ed._is_group()
        states.append(b.pix())
    was = first[y0:y1, x0:x1]
    bad, _mean = _best(states[1], was, (x0, y0), (20, 1200))
    assert bad < 0.02, bad                                                  # the lion on its seal, every part of it
    lion = states[1][1420:1560, 800:960]
    assert (np.abs(lion - np.array(PAPER)).max(axis=2) > 60).mean() > 0.9
    assert _best(states[3], was, (x0, y0), (0, 0))[0] < 0.02
    for n in (2, 1, 0):                                                     # Undo: point by point what it was
        b.ed._undo()
        assert np.array_equal(b.pix(), states[n]), n
    for n in (1, 2, 3):
        b.ed._redo()
        assert np.array_equal(b.pix(), states[n]), n


def test_the_border_goes_on_behind_the_seal(bench):
    b = bench
    first = b.pix()
    b.emblem()
    b.ready()
    b.drag((864, 300), (864, 1500))
    now = b.pix()
    whole = first[72:112, 300:500]                                          # a piece of the border with nothing on it
    ink = (np.abs(whole - np.array(PAPER)).max(axis=2) > 60).mean(axis=1)
    for x in range(620, 1100, 60):
        piece = (np.abs(now[72:112, x:x + 60] - np.array(PAPER)).max(axis=2) > 60).mean(axis=1)
        assert np.abs(piece - ink).max() < 0.35, (x, np.abs(piece - ink).max())
    clean = np.abs(now[130:490, 380:1350] - np.array(PAPER)).max(axis=2)
    assert (clean < 14).mean() > 0.999                                      # and clean paper below it, no specks


def test_only_the_parts_go_along_while_they_are_dragged(bench):
    b = bench
    b.emblem()
    for wait in (False, True):                                              # at once, and once it is cut out
        if wait:
            b.ready()
        still, seen = b.screen(), []
        a = b.at(864, 300)
        b.drag((864, 300), (864, 1000), seen=seen)
        moved = seen[0]
        # beside the ribbon, above the leaves: bare paper of the old place – no square of the page may come with it
        for x, y in ((420, 840), (1300, 840), (500, 1000), (1230, 1000)):
            q = b.at(x, y)
            box = np.s_[q.y() - 8:q.y() + 8, q.x() - 8:q.x() + 8]
            assert np.abs(moved[box] - still[box]).max() < 30, (wait, x, y)
        old = moved[a.y() - 8:a.y() + 8, a.x() - 8:a.x() + 8]               # where the lion stood: paper already
        assert np.abs(old - np.array(PAPER)).max() < 24, wait
        b.found()
        b.ed._undo()
        b.found()
        if not wait:
            b.emblem()


def test_letting_go_is_done_at_once(bench):
    b = bench
    b.emblem()
    b.ready()
    took = b.drag((864, 300), (884, 1500))
    assert took < 0.6, took                                                 # (1.3 s and more before; 0.1 here)
    # let go before it is cut out: it stays where it was let go, and the page follows by itself
    b.found()
    b.ed._undo()
    b.found()
    b.emblem()
    b.c.look = None
    pump(b.app, 0.06)                                                       # (the work has just begun)
    first = b.pix()
    took = b.drag((864, 300), (864, 1500))
    if b.c.waits:
        assert took < 0.3 and np.array_equal(b.pix(), first)
        q = b.at(864, 1500)
        there = b.screen()[q.y() - 8:q.y() + 8, q.x() - 8:q.x() + 8]
        assert (np.abs(there - np.array(PAPER)).max(axis=2) > 40).mean() > 0.8
    b.until(lambda: not b.c.waits)
    assert _best(b.pix(), first[INSIDE[1]:INSIDE[3], INSIDE[0]:INSIDE[2]], INSIDE[:2], (0, 1200))[0] < 0.02


def test_undo_right_after_letting_go_loses_nothing(bench):
    b = bench
    first = b.pix()
    b.emblem()
    b.drag((864, 300), (864, 1500))
    b.ed._undo()                                                            # (perhaps before the move was carried out)
    assert np.array_equal(b.pix(), first)
    b.ed._redo()
    assert _best(b.pix(), first[INSIDE[1]:INSIDE[3], INSIDE[0]:INSIDE[2]], INSIDE[:2], (0, 1200))[0] < 0.02


def test_delete_copy_duplicate_and_arrow_keys(bench, tmp_path):
    b, (x0, y0, x1, y1) = bench, INSIDE
    first = b.pix()
    was = first[y0:y1, x0:x1]
    b.emblem()
    b.key(Qt.Key_Delete)
    gone = b.pix()
    assert (np.abs(gone[130:490, 380:1350] - np.array(PAPER)).max(axis=2) < 14).mean() > 0.999
    b.ed._undo()
    assert np.array_equal(b.pix(), first)
    b.found()
    b.emblem()
    b.key(Qt.Key_C, Qt.ControlModifier)
    b.key(Qt.Key_V, Qt.ControlModifier)
    assert len(b.ed.multi) == PARTS
    down = round(12 / b.k)
    assert _best(b.pix(), was[40:], (x0, y0 + 40), (down, down))[0] < 0.05
    b.ed._undo()
    assert np.array_equal(b.pix(), first)
    b.found()
    b.emblem()
    b.key(Qt.Key_D, Qt.ControlModifier)
    assert _best(b.pix(), was[40:], (x0, y0 + 40), (down, down))[0] < 0.05
    b.ed._undo()
    b.found()
    b.emblem()
    for _ in range(9):
        b.key(Qt.Key_Down)
    b.until(lambda: not b.ed._nudge_timer.isActive() and not b.c.waits)
    assert len(b.ed.multi) == PARTS
    b.ed._undo()
    assert np.array_equal(b.pix(), first)


def test_a_turned_or_moved_part_keeps_its_place_in_the_pile(bench):
    b = bench
    b.emblem()
    b.ready()
    b.drag((864, 300), (864, 1500))
    b.found()
    b.ed._ungroup()
    b.ed._select(None, apply=False)
    names = [i.name for i in pe.images(b.ed.session.doc, 0)][1:]
    assert sorted(names) == ["Left laurel", PICTURE, "Ribbon", "Right laurel", RING]
    seal = next(i for i in pe.images(b.ed.session.doc, 0)[1:] if i.name == RING)
    b.ed._select(seal, apply=False)
    pump(b.app, 0.1)
    b.ed._turned(8)                                                         # the seal turned a little: the lion stays on it
    assert isinstance(b.ed.sel, pe.ImageItem) and b.ed.sel.name == seal.name and po.picture_angle(b.ed.session.doc, b.ed.sel) == 8
    lion = b.pix()[1440:1560, 800:930]
    assert (np.abs(lion - np.array(PAPER)).max(axis=2) > 60).mean() > 0.9
    r = fitz.Rect(b.ed.sel.rect)
    b.ed._moved(r + (4, 4, 4, 4))
    lion = b.pix()[1440:1560, 800:930]
    assert (np.abs(lion - np.array(PAPER)).max(axis=2) > 60).mean() > 0.9
    # Send to back on a scan: right above the paper, not under it
    top = next(i for i in pe.images(b.ed.session.doc, 0)[1:] if i.name == "Left laurel")
    n = len(pe.images(b.ed.session.doc, 0))
    po.layer(b.ed.session.doc, top, False)
    now = pe.images(b.ed.session.doc, 0)
    assert len(now) == n and now[0].width == W and now[1].name == "Left laurel"


def test_the_list_keeps_its_names_and_shows_what_it_means(bench):
    b = bench
    ed = b.ed
    pump(b.app, 0.1)

    def rows():
        return [ed.obj_list.item(i).text() for i in range(ed.obj_list.count())]
    before = rows()
    assert before[:6] == ["Emblem", "Ribbon", PICTURE, RING, "Left laurel", "Right laurel"] and not ed.look_l.isVisible()
    pics = [ed.obj_list.item(i).icon().pixmap(ed.ROW_PIC).toImage() for i, t in enumerate(before) if t in (PICTURE, RING)]
    assert len(pics) == 2 and pics[0] != pics[1] and all(len(np.unique(_px(p).reshape(-1, 3), axis=0)) > 40 for p in pics)
    still = b.screen()
    ed.obj_list.itemEntered.emit(ed.obj_list.item(0))                       # pointing at a row: the page shows it
    assert b.c.point is not None and np.abs(b.screen() - still).max() > 40
    ed._row_pointed(None)
    assert b.c.point is None and np.array_equal(b.screen(), still)
    b.emblem()
    b.ready()
    b.drag((864, 300), (864, 1500))
    counts = [ed.obj_list.count()]
    b.until(lambda: counts.append(ed.obj_list.count()) or not po.searching(ed.session.doc, 0))
    pump(b.app, 0.1)
    counts.append(ed.obj_list.count())
    assert min(counts) >= len(before) and max(counts) <= len(before) + 1, (len(before), counts)
    assert rows().count(RING) == rows().count(PICTURE) == 1 and not any(t.startswith("Picture 1") and W not in map(int, t.split()[1::2])
                                                                  for t in rows())
    ed._undo()
    assert rows() == before and not ed.look_l.isVisible()                   # known at once, nothing looked for again


def test_saved_and_opened_again_it_is_the_same(bench, tmp_path, app, page):  # noqa: F811
    b = bench
    b.emblem()
    b.ready()
    b.drag((864, 300), (864, 1500))
    now = b.pix()
    out = str(tmp_path / "saved.pdf")
    b.ed.session.save_as(out)
    d = fitz.open(out)
    p = d[0].get_pixmap(matrix=fitz.Matrix(1 / b.k, 1 / b.k), alpha=False)
    a = np.frombuffer(p.samples, np.uint8).reshape(p.height, p.width, 3).astype(int)
    assert np.abs(a - now).max() <= 2
    assert [i.name for i in pe.images(d, 0)][-1] == "Ribbon"
    d.close()


def test_two_groups_dont_mix(bench):
    b = bench
    b.emblem()
    b.key(Qt.Key_G, Qt.ControlModifier | Qt.ShiftModifier)                  # (the app's own group is taken apart first)
    assert not any(b.ed._group_of(i) for i in b.ed._page_objects())
    b.ed._select(None, apply=False)
    b.click(*LEFT)
    b.click(*RIGHT, Qt.ShiftModifier)
    b.key(Qt.Key_G, Qt.ControlModifier)
    b.click(*LION)
    b.click(*SEAL, Qt.ShiftModifier)
    b.key(Qt.Key_G, Qt.ControlModifier)
    assert len(b.ed.multi) == 2
    b.ready()
    first = b.pix()
    b.drag((864, 300), (864, 1500))
    b.found()
    now = b.pix()
    leaf = np.s_[150:400, 590:660]
    assert np.abs(now[leaf] - first[leaf]).max(axis=2).mean() < 4           # the leaves stayed
    b.ed._select(None, apply=False)
    b.click(*LEFT)
    assert len(b.ed.multi) == 2 and all(i.rect[1] < 300 for i in b.ed.multi)
    b.ed._select(None, apply=False)
    b.click(864, 1500)
    assert len(b.ed.multi) == 2 and all(i.rect[1] > 600 for i in b.ed.multi)


def test_a_rubber_stamp_on_a_line_stays_print(tmp_path):
    """A line that runs through a stamp is seen in it: nothing is hidden there, and the stamp stays see-through."""
    from udp import scan_objects as so
    img = Image.new("RGB", (900, 500), PAPER)
    d = ImageDraw.Draw(img)
    d.line((40, 250, 860, 250), fill=(30, 30, 34), width=3)
    d.rounded_rectangle((250, 150, 650, 350), 20, outline=RED, width=9)
    d.text((290, 180), "PAID", font=_font(120), fill=RED)
    rgb = np.asarray(img)
    ink, fam, paper = so.look(rgb)
    assert so.hidden_behind(rgb, ink & (fam == so.RED), paper) is None
    # … and one that stops at both sides of a seal goes on behind it
    d.rounded_rectangle((240, 140, 660, 360), 26, fill=PAPER, outline=RED, width=9)
    rgb = np.asarray(img)
    ink, fam, paper = so.look(rgb)
    got = so.hidden_behind(rgb, ink & (fam == so.RED), paper)
    assert got is not None and len(got.bands) == 1 and abs(got.bands[0][0] - 249) <= 2


def test_a_picture_under_another_stays_under_it(tmp_path):
    d = fitz.open()
    p = d.new_page(width=400, height=400)
    for c, r in (((200, 40, 40), (50, 50, 250, 250)), ((40, 40, 200), (100, 100, 200, 200))):
        px = fitz.Pixmap(fitz.csRGB, 20, 20, bytes(c) * 400, 0)
        p.insert_image(fitz.Rect(r), pixmap=px)
    red = pe.images(d, 0)[0]
    pe.move_image(d, red, (60, 70, 260, 270))
    a = d[0].get_pixmap()
    assert a.pixel(150, 150) == (40, 40, 200) and a.pixel(70, 80) == (200, 40, 40) and a.pixel(255, 265) == (200, 40, 40)
    assert [tuple(round(v) for v in i.rect) for i in pe.images(d, 0)] == [(60, 70, 260, 270), (100, 100, 200, 200)]
