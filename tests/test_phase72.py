"""Phase 72: Edit text & pictures – crop pictures with four corners (Normal with ratios – Freeform first – or
Perspective), Ctrl / Alt + drag makes a copy (things on the page and pages in the Pages panel), a right-click menu
(crop, duplicate, copy, delete, layer order, align on the page, flip, turn), Left / Top / Width / Height live, and
moving things fast on pages full of drawings."""
import io
import time

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import pdf_stream as ps

from .test_phase34 import _open, app, pump  # noqa: F401  (app: the shared Qt fixture)
from .test_phase68 import _png, digital


def _px(doc, x, y, pno=0):
    page = doc[pno]
    p = page.get_pixmap(clip=fitz.Rect(x, y, x + 1, y + 1))
    return tuple(p.samples[:3])


def _png_rgb(c, w=40, h=40):
    b = io.BytesIO()
    Image.new("RGB", (w, h), c).save(b, "PNG")
    return b.getvalue()


# ------------------------------------------------------------------ speed on pages full of drawings
def _busy_page(path, n=3000):
    d = fitz.open()
    pg = d.new_page()
    for i in range(n):
        x, y = 20 + (i % 60) * 9, 400 + (i // 60) * 8
        pg.draw_rect(fitz.Rect(x, y, x + 7, y + 5), color=(0, 0, 0), fill=((i % 150) / 150, 0.5, 0.3))
    pg.insert_image(fitz.Rect(400, 60, 500, 160), stream=_png_rgb((0, 0, 200)))
    d.save(str(path))
    return str(path)


def test_drawings_are_grouped_without_comparing_every_pair(tmp_path, monkeypatch):
    calls = []
    real = fitz.Rect.intersects
    monkeypatch.setattr(fitz.Rect, "intersects", lambda self, r: calls.append(1) or real(self, r))
    d = fitz.open(_busy_page(tmp_path / "busy.pdf"))
    t = time.time()
    shapes = po.shapes(d, 0)
    assert calls == [] and time.time() - t < 8                       # (was ~440,000 comparisons through PyMuPDF)
    assert len([s for s in shapes if s.kind == "drawing"]) == 1      # touching squares: one drawing, as before
    d2 = fitz.open(digital(tmp_path / "d.pdf"))                      # the usual page: the same groups as Phase 68
    kinds = sorted(s.kind for s in po.shapes(d2, 0))
    assert kinds == ["background", "drawing", "line", "line", "line"]  # (the logo and its curve touch: one;
    #                                                                   Phase 94: the table's 3 lines, each one)


def test_a_page_is_read_once_until_it_changes(tmp_path, monkeypatch):
    d = fitz.open(digital(tmp_path / "d.pdf"))
    ps.read(d[0], clean=False)
    n = []
    real = ps._tokens
    monkeypatch.setattr(ps, "_tokens", lambda data: n.append(1) or real(data))
    a = ps.read(d[0], clean=False)
    b = ps.read(d[0], clean=False)
    assert n == [] and a.paths == b.paths and a is not b               # cached – callers get their own lists
    d[0].draw_rect(fitz.Rect(10, 10, 20, 20), color=None, fill=(0, 1, 0))
    c = ps.read(d[0], clean=False)
    assert n and len(c.paths) == len(a.paths) + 1                       # a change: read again


# ------------------------------------------------------------------ layer order, flip, cut, copy with an offset
def test_layer_order_flip_and_perspective_cut():
    d = fitz.open()
    pg = d.new_page(width=300, height=300)
    pg.insert_image(fitz.Rect(50, 50, 150, 150), stream=_png_rgb((255, 0, 0)))
    pg.insert_image(fitz.Rect(100, 100, 200, 200), stream=_png_rgb((0, 0, 255)))
    assert _px(d, 125, 125) == (0, 0, 255)
    red = next(i for i in pe.images(d, 0) if round(i.rect[0]) == 50)
    po.layer(d, red, True)
    assert _px(d, 125, 125) == (255, 0, 0)                              # brought to the front
    red = next(i for i in pe.images(d, 0) if round(i.rect[0]) == 50)
    po.layer(d, red, False)
    assert _px(d, 125, 125) == (0, 0, 255)                              # sent to the back
    sh = pg.new_shape()
    sh.draw_rect(fitz.Rect(150, 150, 250, 250))
    sh.finish(fill=(0, 1, 0), color=None)
    sh.commit()
    green = next(o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "drawing")
    po.layer(d, green, False)
    assert _px(d, 175, 175) == (0, 0, 255) and _px(d, 225, 225) == (0, 255, 0)
    # a drawing mirrored – still lines and fills (no picture made)
    d2 = fitz.open()
    p2 = d2.new_page(width=300, height=300)
    s2 = p2.new_shape()
    s2.draw_polyline([(50, 50), (150, 70), (50, 150), (50, 50)])         # pointing right, its tip high
    s2.finish(fill=(1, 0, 0), color=None, closePath=True)
    s2.commit()
    tri = po.shapes(d2, 0)[0]
    assert _px(d2, 55, 60) == (255, 0, 0) and _px(d2, 140, 70) == (255, 0, 0)
    po.flip(d2, tri, True)
    assert _px(d2, 55, 60) == (255, 255, 255) and _px(d2, 145, 60) == (255, 0, 0)
    tri = po.shapes(d2, 0)[0]
    po.flip(d2, tri, False)                                            # its tip low now
    assert _px(d2, 55, 130) == (255, 0, 0) and _px(d2, 55, 70) == (255, 255, 255)
    assert pe.images(d2, 0) == []
    # a crooked sheet in a photo, cut with perspective
    im = Image.new("RGB", (400, 400), (255, 255, 255))
    ImageDraw.Draw(im).polygon([(80, 60), (330, 100), (300, 340), (60, 300)], fill=(0, 120, 0))
    b = io.BytesIO()
    im.save(b, "PNG")
    d3 = fitz.open()
    d3.new_page(width=400, height=400).insert_image(fitz.Rect(0, 0, 400, 400), stream=b.getvalue())
    place = po.cut_picture(d3, pe.images(d3, 0)[0], [(80, 60), (330, 100), (300, 340), (60, 300)], True)
    a = d3[0].get_pixmap(clip=place)
    arr = np.frombuffer(a.samples, np.uint8).reshape(a.height, a.width, 3)
    assert (arr[..., 1] > 100).mean() > 0.97 and (arr[..., 0] < 60).mean() > 0.97   # only the sheet, straight
    # copy with a separate offset across and down (Ctrl / Alt + drag)
    d4 = fitz.open()
    d4.new_page().insert_image(fitz.Rect(10, 10, 60, 60), stream=_png(20, 20, (9, 9, 9)))
    clip = po.make_clip(d4, pe.images(d4, 0))
    assert po.paste_clip(d4, 0, clip, (100, 30)) == [(110.0, 40.0, 160.0, 90.0)]


def test_pages_copied_where_they_are_dropped(tmp_path):
    d = fitz.open()
    for i in range(5):
        d.new_page().insert_text((50, 50), f"P{i}")
    d.save(str(tmp_path / "p.pdf"))
    s = pe.EditSession(str(tmp_path / "p.pdf"))
    assert s.duplicate_pages([3, 4], 1) == [0, -1, -1, 1, 2, 3, 4]
    assert [s.doc[i].get_text().strip() for i in range(7)] == ["P0", "P3", "P4", "P1", "P2", "P3", "P4"]
    s.duplicate_pages([0], 7)
    assert s.doc[7].get_text().strip() == "P0"


# ------------------------------------------------------------------ in the editor
def _pic_page(tmp_path):
    d = fitz.open()
    pg = d.new_page()
    im = Image.new("RGB", (400, 300), (255, 255, 255))
    ImageDraw.Draw(im).polygon([(60, 40), (340, 70), (320, 270), (40, 250)], fill=(0, 120, 0))
    b = io.BytesIO()
    im.save(b, "PNG")
    pg.insert_image(fitz.Rect(100, 100, 500, 400), stream=b.getvalue())
    pg.insert_text((60, 600), "Keep this sentence", fontsize=11)
    d.save(str(tmp_path / "pic.pdf"))
    return str(tmp_path / "pic.pdf")


def test_crop_with_corners_ratios_and_perspective(app, settings, tmp_path):  # noqa: F811
    from PySide6.QtTest import QTest
    page, ed = _open(app, settings, _pic_page(tmp_path))
    c = ed.view.canvas
    ed._clicked(300, 250)
    assert isinstance(ed.sel, pe.ImageItem)
    ed.i_crop.setChecked(True)                                          # the corners on the picture's corners
    assert ed._cropping and c.crop_quad is not None and ed.crop_box.isVisibleTo(ed)
    assert ed.crop_ratio.currentText() == "Freeform" and ed.crop_kind.currentData() == "normal"
    assert fitz.Rect(c.crop_rect()) == fitz.Rect(100, 100, 500, 400)
    ed.crop_ratio.setCurrentIndex(ed.crop_ratio.findText("1 : 1 (square)"))
    r = c.crop_rect()
    assert abs(r.width - r.height) < 0.5 and abs(r.height - 300) < 0.5   # the biggest square inside, centred
    c._crop_grab = (2, QPointF(0, 0), [fitz.Point(q) for q in c.crop_quad])   # bottom-right dragged in
    c._crop_drag(QPointF(*(tuple(fitz.Point(400, 350) * c.to_disp))))
    r = c.crop_rect()
    assert abs(r.width - r.height) < 0.5                                # still a square
    QTest.keyClick(c, Qt.Key_Z, Qt.ControlModifier)                     # Ctrl+Z: the crop is left
    assert not ed._cropping and c.crop_quad is None
    ed._select(next(o for o in pe.images(ed.session.doc, 0)), apply=False)
    ed.i_crop.setChecked(True)
    ed.crop_kind.setCurrentIndex(ed.crop_kind.findData("perspective"))
    assert not ed.crop_ratio.isEnabled()
    old = [fitz.Point(q) for q in c.crop_quad]
    c._crop_grab = (0, QPointF(0, 0), old)
    c._crop_drag(QPointF(*(tuple(fitz.Point(160, 130) * c.to_disp))))
    assert c.crop_quad[1] == old[1] and c.crop_quad[3] == old[3]         # one corner on its own
    c.crop_quad = [fitz.Point(160, 140), fitz.Point(440, 170), fitz.Point(420, 370), fitz.Point(140, 350)]
    QTest.keyClick(c, Qt.Key_Return)                                     # Enter: applied
    assert not ed._cropping and "Cropped" in ed.result.msg.text()
    pic = pe.images(ed.session.doc, 0)[0]
    a = ed.session.doc[0].get_pixmap(clip=pic.rect)
    arr = np.frombuffer(a.samples, np.uint8).reshape(a.height, a.width, 3)
    assert (arr[..., 1] > 100).mean() > 0.95                             # the green sheet, set straight
    ed._undo()
    assert len(pe.images(ed.session.doc, 0)) == 1 and fitz.Rect(pe.images(ed.session.doc, 0)[0].rect) == \
        fitz.Rect(100, 100, 500, 400)
    page.close()


def test_live_values_typing_and_a_ghost_while_dragging(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, digital(tmp_path / "d.pdf"))
    c = ed.view.canvas
    ed._clicked(450, 350)
    assert isinstance(ed.sel, pe.ImageItem) and not hasattr(ed, "i_apply")
    # dragging: the values follow, and the picture's pixels follow the pointer
    start = QPointF(*(tuple(fitz.Point(450, 350) * c.to_disp)))
    c.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, start, start, Qt.LeftButton, Qt.LeftButton,
                                  Qt.NoModifier))
    assert c._ghost is not None
    to = start + QPointF(40, 20)
    c.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, to, to, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    zoom = c.to_disp.a
    assert abs(ed.i_x.value() - (400 + 40 / zoom)) < 0.6 and abs(ed.i_y.value() - (300 + 20 / zoom)) < 0.6
    c.grab()                                                             # (painted with the ghost – no error)
    c.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, to, to, Qt.LeftButton, Qt.NoButton,
                                    Qt.NoModifier))
    assert c._ghost is None and "Moved" in ed.result.msg.text()
    # typing: the frame follows at once, the picture a moment later (or at once with Enter)
    ed.i_x.setValue(100)
    assert abs(c.selected.x0 - 100) < 0.01
    ed._typed_now()
    pic = next(o for o in pe.images(ed.session.doc, 0) if o.inline < 0)
    assert abs(pic.rect[0] - 100) < 0.6
    ed.i_keep.setChecked(True)
    w = ed.i_w.value()
    ed.i_h.setValue(ed.i_h.value() * 2)                                  # proportions kept from the height too
    assert abs(ed.i_w.value() - 2 * w) < 0.6
    page.close()


def test_ctrl_or_alt_drag_makes_a_copy(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, digital(tmp_path / "d.pdf"))
    c = ed.view.canvas
    for mod in (Qt.AltModifier, Qt.ControlModifier):
        ed._clicked(450, 350)
        n = len([o for o in pe.images(ed.session.doc, 0) if o.inline < 0])
        box = fitz.Rect(ed.sel.rect)
        start = QPointF(*(tuple((box.tl + (10, 10)) * c.to_disp)))
        c.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, start, start, Qt.LeftButton, Qt.LeftButton,
                                      mod))
        assert c._drag[0] == "copy"
        to = start - QPointF(150, 0)
        c.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, to, to, Qt.NoButton, Qt.LeftButton, mod))
        c.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, to, to, Qt.LeftButton, Qt.NoButton, mod))
        pics = [o for o in pe.images(ed.session.doc, 0) if o.inline < 0]
        assert len(pics) == n + 1 and any(fitz.Rect(p.rect) == box for p in pics)   # the original stays
        assert "Copied" in ed.result.msg.text()
        ed._undo()
    # Ctrl + click (no drag) still adds to the selection, as before
    ed._clicked(450, 350)
    p = QPointF(*(tuple(fitz.Point(450, 350) * c.to_disp)))
    c.mousePressEvent(QMouseEvent(QMouseEvent.MouseButtonPress, p, p, Qt.LeftButton, Qt.LeftButton,
                                  Qt.ControlModifier))
    c.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, p, p, Qt.LeftButton, Qt.NoButton,
                                    Qt.ControlModifier))
    assert len([o for o in pe.images(ed.session.doc, 0) if o.inline < 0]) == 1
    page.close()


def test_the_right_click_menu(app, settings, tmp_path, monkeypatch):  # noqa: F811
    page, ed = _open(app, settings, digital(tmp_path / "d.pdf"))
    shown = []

    def fake_exec(menu, *_a):
        shown.append({a.text().split("\t")[0]: a for a in menu.actions()})
        for a in menu.actions():
            if a.menu():
                shown[-1].update({f"{a.text()}/{b.text()}": b for b in a.menu().actions()})
    monkeypatch.setattr(ed, "_run_menu", lambda m, _pos: fake_exec(m))
    c = ed.view.canvas
    ed._menu_at(450, 350, c.mapToGlobal(c.rect().center()))              # on the picture: it gets selected
    assert isinstance(ed.sel, pe.ImageItem)
    acts = shown[-1]
    # (Phase 143, his yes of 29 Dec: the two flips and the turn share one entry, "Turn and flip")
    for want in ("Crop…", "Duplicate", "Copy", "Delete", "Layer order", "Align on the page", "Turn and flip/Flip horizontally",
                 "Turn and flip/Flip vertically", "Turn and flip/Turn 90°", "Layer order/Bring to front", "Layer order/Send to back",
                 "Align on the page/Left", "Align on the page/Bottom"):
        assert want in acts, want
    acts["Align on the page/Left"].trigger()
    pic = next(o for o in pe.images(ed.session.doc, 0) if o.inline < 0)
    assert abs(pic.rect[0]) < 0.6
    acts = shown[-1]
    ed._menu_at(pic.rect[0] + 5, pic.rect[1] + 5, c.mapToGlobal(c.rect().center()))
    shown[-1]["Align on the page/Bottom"].trigger()
    pic = next(o for o in pe.images(ed.session.doc, 0) if o.inline < 0)
    assert abs(pic.rect[3] - ed.session.doc[0].rect.y1) < 0.6
    ed._menu_at(pic.rect[0] + 5, pic.rect[1] + 5, c.mapToGlobal(c.rect().center()))
    shown[-1]["Crop…"].trigger()
    assert ed._cropping
    ed._end_crop()
    # a drawing: flip and layer order; the page's background: no layer order / flip
    ed._menu_at(150, 150, c.mapToGlobal(c.rect().center()))
    assert isinstance(ed.sel, po.ShapeItem) and "Turn and flip/Flip horizontally" in shown[-1] and "Crop…" not in shown[-1]
    shown[-1]["Turn and flip/Flip horizontally"].trigger()
    assert "Mirrored" in ed.result.msg.text()
    ed._menu_at(150, 150, c.mapToGlobal(c.rect().center()))
    shown[-1]["Layer order/Send to back"].trigger()
    assert "Sent to the back" in ed.result.msg.text()
    ed._select(next(o for o in po.objects(ed.session.doc, 0) if isinstance(o, po.ShapeItem) and
                    o.kind == "background"), apply=False)
    ed._object_menu(c.mapToGlobal(c.rect().center()))
    assert "Layer order" not in shown[-1] and "Turn and flip/Flip horizontally" not in shown[-1] and "Delete" in shown[-1]
    # the "On this page" list has the same menu
    ed.obj_list.customContextMenuRequested.emit(ed.obj_list.rect().center())
    assert "Delete" in shown[-1]
    page.close()


def test_pages_panel_ctrl_drag_copies(app, settings, tmp_path):  # noqa: F811
    d = fitz.open()
    for i in range(3):
        d.new_page().insert_text((50, 50), f"P{i}")
    d.save(str(tmp_path / "p.pdf"))
    page, ed = _open(app, settings, str(tmp_path / "p.pdf"))
    ed.pages.list.copied.emit([0], 3)
    pump(app, 0.2)
    doc = ed.session.doc
    assert doc.page_count == 4 and doc[3].get_text().strip() == "P0" and "Copied" in ed.result.msg.text()
    ed.pages.list.moved.emit([3], 0)                                     # (a plain drag still moves)
    pump(app, 0.2)
    assert ed.session.doc.page_count == 4
    page.close()
