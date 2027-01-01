"""Phase 68: Edit text & pictures – everything on a page can be selected, deleted, moved and copied.

68A: pictures written into the page itself (inline), drawings (logos, coloured boxes, page backgrounds), photos
inside a scanned page; one click selects a text box (Delete removes it, the arrow keys move it, typing edits it);
several things at once (drag a box, Shift + click, Ctrl+A); the "On this page" list; copy & paste to another page;
crop / turn / mirror a picture; Erase area. udp/page_objects.py, udp/pdf_stream.py."""
import binascii
import io
import os

import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import pdf_stream as ps

from .test_phase34 import _open, app, pump  # noqa: F401  (app: the shared Qt fixture)


# ------------------------------------------------------------------ test pages
def _png(w, h, colour):
    b = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(b, "PNG")
    return b.getvalue()


def _add_inline(doc, page, rect, rgb=(0, 128, 0)):
    """An inline picture (BI … ID … EI), as some programs write icons and stamps."""
    raw = Image.new("RGB", (4, 4), rgb).tobytes()
    m = fitz.Rect(rect)
    y = page.rect.height - m.y1                         # (PDF space: y upwards)
    cont = (f"q {m.width:g} 0 0 {m.height:g} {m.x0:g} {y:g} cm BI /W 4 /H 4 /CS /RGB /BPC 8 /F /AHx ID "
            .encode() + binascii.hexlify(raw) + b"> EI Q")
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, cont)
    arr = page.get_contents() + [xref]
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in arr) + "]")


def digital(path, background=True):
    """A normal PDF: a grey page background, a logo (circle + curve), a table, text, a picture, an inline icon."""
    doc = fitz.open()
    page = doc.new_page()
    if background:
        page.draw_rect(page.rect, color=None, fill=(0.85, 0.85, 0.85))
    page.draw_circle((150, 150), 40, color=(1, 0, 0), fill=(1, 0.8, 0))
    page.draw_bezier((100, 220), (130, 180), (170, 260), (200, 220), color=(0, 0, 1), width=3)
    for y in (400, 420, 440):
        page.draw_line((50, y), (300, y))                    # table lines: not a "drawing"
    page.insert_text((60, 415), "Cell text", fontsize=11)
    page.insert_text((60, 600), "Keep this sentence", fontsize=11)
    page.insert_image(fitz.Rect(400, 300, 500, 400), stream=_png(50, 50, (0, 0, 200)))
    _add_inline(doc, page, (400, 100, 460, 160))
    doc.save(str(path))
    return str(path)


def _photo(w, h):
    rng = np.random.default_rng(1)
    y, x = np.mgrid[0:h, 0:w]
    a = np.dstack([(x * 255 / w), (y * 200 / h) + 30, 120 + 80 * np.sin(x / 17.0)]).astype(np.float32)
    a += rng.normal(0, 12, a.shape)
    img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    ImageDraw.Draw(img).ellipse((w * 0.3, h * 0.2, w * 0.7, h * 0.8), fill=(200, 160, 130))
    return img


def scan(path, rotate=0, gray_photo=False):
    """A scanned letter: lines of text and a photo on yellowish paper – one big picture, no text in the PDF."""
    src = fitz.open()
    p = src.new_page(width=596, height=842)
    p.draw_rect(p.rect, color=None, fill=(0.93, 0.92, 0.88))
    y = 100
    for t in ["Fee of Rs 100 is payable by every candidate", "Note: The closing date is 26 September",
              "Online payment directly to the bank account", "Applicants must bring a photo ID card"]:
        p.insert_text((72, y), t, fontsize=12, color=(0.2, 0.2, 0.22))
        y += 28
    ph = _photo(300, 220)
    if gray_photo:
        ph = ph.convert("L").convert("RGB")
    b = io.BytesIO()
    ph.save(b, "PNG")
    p.insert_image(fitz.Rect(300, 300, 520, 460), stream=b.getvalue())
    y = 520
    for _i in range(8):
        p.insert_text((72, y), "This paragraph of text continues over several lines to look like a letter.",
                      fontsize=11, color=(0.2, 0.2, 0.2))
        y += 18
    data = p.get_pixmap(dpi=150).tobytes("jpg", jpg_quality=85)
    out = fitz.open()
    if rotate:
        sp = out.new_page(width=842, height=596)
        sp.set_rotation(rotate)
        r = sp.rect * sp.derotation_matrix
        r.normalize()
        sp.insert_image(r, stream=data, rotate=rotate)
    else:
        out.new_page(width=596, height=842).insert_image(fitz.Rect(0, 0, 596, 842), stream=data)
    out.save(str(path))
    return str(path)


def px(doc, x, y, pno=0):
    p = doc[pno].get_pixmap(clip=fitz.Rect(x - 1, y - 1, x + 1, y + 1))
    return tuple(p.pixel(0, 0))


def near(a, b, tol=12):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ------------------------------------------------------------------ the page's commands
def test_reading_the_page_commands_is_exact():
    data = (b"% a comment with ( and EI inside\n q 1 0 0 1 10 20 cm 0 0 50 40 re f Q "
            b"BT /F1 12 Tf (a (nested) string \\) with re f) Tj ET "
            b"[1 2] 0 d 5 5 m 100 5 l S "
            b"q 30 0 0 30 200 200 cm BI /W 2 /H 1 /CS /G /BPC 8 ID \x00EI\xff EI Q 7 7 m 8 8 l n")
    doc = fitz.open()
    page = doc.new_page(width=300, height=300)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, data)
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    c = ps.read(page, clean=False)
    assert [p.op for p in c.paths] == ["f", "S"]                 # (the text's "re f" and the "n" path don't count)
    assert tuple(c.paths[0].rect) == (10, 240, 60, 280) and c.paths[0].only_rects
    assert c.paths[1].straight and not c.paths[1].curved
    assert len(c.inline) == 1 and tuple(c.inline[0].rect) == (200, 70, 230, 100)
    assert data[c.inline[0].end - 2:c.inline[0].end] == b"EI"


# ------------------------------------------------------------------ what can be selected
def test_inline_pictures_drawings_and_backgrounds_are_found(tmp_path):
    d = fitz.open(digital(tmp_path / "d.pdf"))
    objs = po.objects(d, 0)
    labels = [po.label(o) for o in objs]
    assert "Page background (grey)" in labels
    assert "Picture 50 × 50" in labels and "Picture 4 × 4 (inline)" in labels
    drawings = [o for o in objs if isinstance(o, po.ShapeItem) and o.kind == "drawing"]
    assert len(drawings) == 1                                   # circle + curve close together: one logo
    assert fitz.Rect(drawings[0].rect) == fitz.Rect(100, 110, 200, 260)
    # the table's lines are not a drawing; clicking between them finds nothing but the background
    assert isinstance(pe.hit(d, 0, 200, 430), po.ShapeItem) and pe.hit(d, 0, 200, 430).kind == "background"
    assert isinstance(pe.hit(d, 0, 430, 130), pe.ImageItem) and pe.hit(d, 0, 430, 130).inline == 0
    assert isinstance(pe.hit(d, 0, 150, 150), po.ShapeItem) and pe.hit(d, 0, 150, 150).kind == "drawing"
    plain = fitz.open(digital(tmp_path / "white.pdf", background=False))
    assert not [o for o in po.objects(plain, 0) if isinstance(o, po.ShapeItem) and o.kind == "background"]
    assert pe.hit(plain, 0, 200, 430) is None


def test_photos_inside_a_scan_are_found_and_text_is_not(tmp_path):
    for i, kw in enumerate(({}, {"gray_photo": True})):
        d = fitz.open(scan(tmp_path / f"s{i}.pdf", **kw))         # (Phase 109.4: a file of its own – Windows can't
        #                                                           write over s.pdf while the last one holds it)
        [p] = po.scan_pictures(d, 0)
        r = fitz.Rect(p.rect)
        assert abs(r.x0 - 300) < 4 and abs(r.y0 - 300) < 4 and abs(r.x1 - 520) < 4 and abs(r.y1 - 460) < 4
        assert isinstance(pe.hit(d, 0, 410, 380), po.ScanPicture)
        assert isinstance(pe.hit(d, 0, 150, 100), pe.ImageItem)          # the text area: the scan itself
    r = fitz.open(scan(tmp_path / "rot.pdf", rotate=90))
    [p] = po.scan_pictures(r, 0)
    shown = fitz.Rect(p.rect) * r[0].rotation_matrix
    shown.normalize()
    assert abs(shown.x0 - 300) < 4 and abs(shown.y1 - 460) < 4         # where it is seen on the turned page


# ------------------------------------------------------------------ changes
def test_deleting_pictures_leaves_nothing_behind(tmp_path):
    d = fitz.open(digital(tmp_path / "d.pdf"))
    inline = next(o for o in po.objects(d, 0) if isinstance(o, pe.ImageItem) and o.inline >= 0)
    assert near(px(d, 430, 130), (0, 128, 0))
    po.remove(d, inline)
    assert near(px(d, 430, 130), (216, 216, 216))                       # the grey background under it stays
    pic = next(o for o in po.objects(d, 0) if isinstance(o, pe.ImageItem))
    po.remove(d, pic)
    assert pe.images(d, 0) == []                                        # (no invisible 1 × 1 stub left)
    assert "Keep this sentence" in d[0].get_text() and "Cell text" in d[0].get_text()
    # a picture used on two pages: deleting it on one keeps the other
    two = fitz.open()
    data = _png(20, 20, (200, 0, 0))
    for _i in range(2):
        two.new_page().insert_image(fitz.Rect(10, 10, 60, 60), stream=data)
    xref = pe.images(two, 0)[0].xref
    two[1].insert_image(fitz.Rect(10, 10, 60, 60), xref=xref)
    po.remove(two, pe.images(two, 0)[0])
    assert pe.images(two, 0) == [] and len(pe.images(two, 1)) >= 1


def test_drawings_delete_move_copy_and_the_background(tmp_path):
    d = fitz.open(digital(tmp_path / "d.pdf"))
    logo = next(o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "drawing")
    po.move(d, logo, (300, 500, 400, 650))
    assert near(px(d, 150, 150), (216, 216, 216)) and near(px(d, 350, 540), (255, 204, 0))
    moved = next(o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "drawing")
    assert fitz.Rect(moved.rect) == fitz.Rect(300, 500, 400, 650)      # (its box doesn't grow)
    po.move(d, moved, (50, 50, 150, 200))                               # a moved drawing moves again
    again = next(o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "drawing")
    assert fitz.Rect(again.rect) == fitz.Rect(50, 50, 150, 200) and near(px(d, 350, 540), (216, 216, 216))
    po.duplicate(d, again, (250, 50, 350, 200))
    assert len([o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "drawing"]) == 2
    bg = next(o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "background")
    po.remove(d, bg)
    assert near(px(d, 500, 800), (255, 255, 255)) and near(px(d, 100, 90), (255, 204, 0))
    lines = [x for x in d[0].get_drawings() if x["rect"].height < 1 and x["rect"].width > 200]
    assert len(lines) == 3 and "Cell text" in d[0].get_text()           # table and text untouched
    for o in [o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem)]:
        po.remove(d, o)
    assert near(px(d, 100, 90), (255, 255, 255)) and len(lines) == 3
    d.save(str(tmp_path / "out.pdf"))                                   # a valid file
    assert fitz.open(str(tmp_path / "out.pdf"))[0].get_text().count("Cell text") == 1


def test_a_mirrored_picture_stays_mirrored_when_moved(tmp_path):
    img = Image.new("RGB", (40, 20), (255, 0, 0))
    ImageDraw.Draw(img).rectangle((20, 0, 39, 19), fill=(0, 0, 255))   # red left, blue right
    b = io.BytesIO()
    img.save(b, "PNG")
    doc = fitz.open()
    page = doc.new_page()
    xref = page.insert_image(fitz.Rect(100, 100, 300, 200), stream=b.getvalue())
    # mirror it in the page's commands: the picture shows blue on the left
    page.clean_contents()
    c = page.get_contents()[0]
    doc.update_stream(c, doc.xref_stream(c).replace(b"200 0 0 100 100 642 cm", b"-200 0 0 100 300 642 cm"))
    assert near(px(doc, 120, 150), (0, 0, 255)) and xref
    pe.move_image(doc, pe.images(doc, 0)[0], (100, 300, 300, 400))
    assert near(px(doc, 120, 350), (0, 0, 255)) and near(px(doc, 280, 350), (255, 0, 0))


def test_a_photo_in_a_scan_is_deleted_for_real_and_moved_out(tmp_path):
    d = fitz.open(scan(tmp_path / "s.pdf"))
    [p] = po.scan_pictures(d, 0)
    paper = px(d, 60, 300)
    po.remove(d, p)
    assert po.last_route == "changed" and near(px(d, 410, 380), paper, 8)
    # the photo's pixels are gone from the file, not covered
    scan_xref = pe.images(d, 0)[0].xref
    pix = fitz.Pixmap(d, scan_xref)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    k = pix.width / 596
    assert near(tuple(a[int(380 * k), int(410 * k)]), paper, 8)         # the paper's colour, no photo
    assert len(pe.images(d, 0)) == 1 and po.scan_pictures(d, 0) == []
    assert "letter" not in d[0].get_text()                              # (and no text was added)
    # move: cut out of the scan, a picture of its own from then on
    d = fitz.open(scan(tmp_path / "s2.pdf"))
    [p] = po.scan_pictures(d, 0)
    po.move(d, p, (60, 300, 280, 460))
    assert near(px(d, 480, 380), paper, 8) and near(px(d, 170, 380), (200, 161, 130), 20)
    pics = [o for o in po.objects(d, 0) if isinstance(o, pe.ImageItem)]
    assert len(pics) == 2 and po.scan_pictures(d, 0) == []
    # a turned scan
    r = fitz.open(scan(tmp_path / "rot.pdf", rotate=90))
    [p] = po.scan_pictures(r, 0)
    po.remove(r, p)
    assert po.last_route == "changed" and po.scan_pictures(r, 0) == []


def test_erase_area_crop_turn_and_flip(tmp_path):
    d = fitz.open(digital(tmp_path / "d.pdf", background=False))
    assert po.erase_area(d, 0, (55, 400, 120, 420)) == "page"
    assert "Cell text" not in d[0].get_text() and "Keep this sentence" in d[0].get_text()
    pic = next(o for o in po.objects(d, 0) if isinstance(o, pe.ImageItem) and o.inline < 0)
    po.crop_picture(d, pic, (400, 300, 450, 400))
    [cropped] = [o for o in pe.images(d, 0) if o.inline < 0]
    assert fitz.Rect(cropped.rect) == fitz.Rect(400, 300, 450, 400) and cropped.width == 25
    po.turn_picture(d, cropped, 1)
    [turned] = [o for o in pe.images(d, 0) if o.inline < 0]
    assert fitz.Rect(turned.rect) == fitz.Rect(375, 325, 475, 375)       # turned around its centre
    po.flip_picture(d, turned)
    assert len([o for o in pe.images(d, 0) if o.inline < 0]) == 1
    s = fitz.open(scan(tmp_path / "s.pdf"))
    assert po.erase_area(s, 0, (60, 85, 400, 105)) == "scan"             # on a scan: its pixels become paper
    assert near(px(s, 150, 97), px(s, 60, 300), 8)


def test_copy_and_paste_to_another_page(tmp_path):
    d = fitz.open(digital(tmp_path / "d.pdf", background=False))
    d.new_page()
    items = [o for o in po.objects(d, 0) if not (isinstance(o, po.ShapeItem) and o.kind == "background")]
    text = next(b for b in pe.text_blocks(d, 0) if b.text == "Keep this sentence")
    clip = po.make_clip(d, items + [text])
    placed = po.paste_clip(d, 1, clip)
    assert len(placed) == len(items) + 1
    assert "Keep this sentence" in d[1].get_text()
    assert len(pe.images(d, 1)) == 2 and \
        len([o for o in po.objects(d, 1) if isinstance(o, po.ShapeItem) and o.kind == "drawing"]) == 1
    assert len([o for o in po.objects(d, 1) if getattr(o, "kind", "") == "line"]) == 3   # (Phase 94: lines too)
    assert near(px(d, 150, 150, 1), (255, 204, 0))


# ------------------------------------------------------------------ the editor
def _click_text(ed, text):
    b = next(b for b in pe.text_blocks(ed.session.doc, ed.view.pno) if text in b.text)
    ed._clicked(b.rect[0] + 2, b.rect[1] + 2)
    return b


def test_one_click_selects_the_box_delete_removes_it(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, digital(tmp_path / "d.pdf"))
    _click_text(ed, "Keep this")
    pump(app)
    assert ed.inline.isVisible() and ed.inline.box_mode and not ed.t_mode.isVisibleTo(ed)   # (88: in Help & tips)
    QTest.keyClick(ed.inline, Qt.Key_Delete)                            # the box goes
    pump(app)
    assert "Keep this sentence" not in ed.session.doc[0].get_text() and ed.sel is None
    ed._undo()
    assert "Keep this sentence" in ed.session.doc[0].get_text()
    # typing starts editing: then Delete deletes letters, not the box
    _click_text(ed, "Keep this")
    pump(app)
    QTest.keyClick(ed.inline, Qt.Key_Return)          # (Phase 97: Enter – editing the words now; other keys don't)
    assert not ed.inline.box_mode
    QTest.keyClick(ed.inline, Qt.Key_Home)
    QTest.keyClick(ed.inline, Qt.Key_Delete)
    assert ed.inline.toPlainText() == "eep this sentence"
    QTest.keyClick(ed.inline, Qt.Key_Escape)
    # F2 starts editing too; a click into the text as well
    _click_text(ed, "Keep this")
    pump(app)
    QTest.keyClick(ed.inline, Qt.Key_F2)
    assert not ed.inline.box_mode
    page.close()


def test_arrow_keys_move_the_selection(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, digital(tmp_path / "d.pdf"))
    ed._clicked(450, 350)                                               # the picture
    assert isinstance(ed.sel, pe.ImageItem)
    for _i in range(3):
        QTest.keyClick(ed.view.canvas, Qt.Key_Right, Qt.ShiftModifier)  # 10 points each
    QTest.keyClick(ed.view.canvas, Qt.Key_Down)
    ed._nudge_timer.stop()
    ed._apply_nudge()
    [pic] = [o for o in pe.images(ed.session.doc, 0) if o.inline < 0]
    assert tuple(pic.rect) == pytest.approx((430, 301, 530, 401), abs=0.001)   # (30 Dec 2026: moved in place in the page)
    assert isinstance(ed.sel, pe.ImageItem) and fitz.Rect(ed.sel.rect) == fitz.Rect(pic.rect)
    # a text box moves with the arrow keys too (one undo step for the whole move)
    steps = ed.session.undo_steps()
    _click_text(ed, "Keep this")
    pump(app)
    for _i in range(2):
        QTest.keyClick(ed.inline, Qt.Key_Down, Qt.ShiftModifier)
    ed._nudge_timer.stop()
    ed._apply_nudge()
    moved = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text == "Keep this sentence")
    assert moved.baseline == pytest.approx(620, abs=0.6) and ed.session.undo_steps() == steps + 1
    page.close()


def test_several_at_once_box_shift_click_and_the_list(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, digital(tmp_path / "d.pdf"))
    assert ed._marquee_ok(560, 700)                                     # the grey background: a box can start
    assert not ed._marquee_ok(150, 150)                                 # on the logo: it is clicked
    ed._marquee(fitz.Rect(55, 90, 520, 420))                            # logo, picture, inline icon, cell text
    kinds = sorted(type(i).__name__ for i in ed.multi)
    assert kinds == ["ImageItem", "ImageItem", "ShapeItem", "TextBlock"] and ed.props.currentIndex() == 3
    assert len(ed.obj_list.selectedItems()) == 4
    steps = ed.session.undo_steps()
    QTest.keyClick(ed.view.canvas, Qt.Key_Delete)
    pump(app)
    doc = ed.session.doc
    assert ed.session.undo_steps() == steps + 1 and "Cell text" not in doc[0].get_text()
    assert [o for o in pe.images(doc, 0)] == [] and "Keep this sentence" in doc[0].get_text()
    ed._undo()
    # Shift + click adds, again takes away
    ed._clicked(450, 350)
    ed.view.canvas.mods = Qt.ShiftModifier
    ed._clicked(150, 150)
    assert len(ed.multi) == 2
    ed._clicked(150, 150)
    ed.view.canvas.mods = Qt.NoModifier
    assert ed.multi == [] and isinstance(ed.sel, pe.ImageItem)
    # drag the two together
    ed._clicked(450, 350)
    ed.view.canvas.mods = Qt.ShiftModifier
    ed._clicked(430, 130)
    ed.view.canvas.mods = Qt.NoModifier
    box = fitz.Rect(ed.view.canvas.selected)
    ed._moved(box + (-300, 300, -300, 300))
    rects = sorted(tuple(o.rect) for o in pe.images(ed.session.doc, 0))
    assert rects == [(100.0, 400.0, 160.0, 460.0), (100.0, 600.0, 200.0, 700.0)] and len(ed.multi) == 2
    # the list: a row picks it
    ed._select(None, apply=False)
    rows = [ed.obj_list.item(i).text() for i in range(ed.obj_list.count())]
    assert any(r.startswith("Text: Keep this") for r in rows) and "Page background (grey)" in rows
    pump(app, 0.2)
    row = next(i for i, r in enumerate(rows) if r.startswith("Text: Keep this"))
    pos = ed.obj_list.visualItemRect(ed.obj_list.item(row)).center()
    QTest.mouseClick(ed.obj_list.viewport(), Qt.LeftButton, Qt.NoModifier, pos)    # a real click on a row
    pump(app, 0.2)
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.text == "Keep this sentence"
    assert ed.obj_list.count() == len(rows) and [i.row() for i in ed.obj_list.selectedIndexes()] == [row]
    ed._select(None, apply=False)
    ed.obj_list.item(rows.index("Page background (grey)")).setSelected(True)
    assert isinstance(ed.sel, po.ShapeItem) and not ed.view.canvas.movable
    QTest.keyClick(ed.obj_list, Qt.Key_Delete)
    assert near(px(ed.session.doc, 560, 800), (255, 255, 255))
    page.close()


def test_copy_paste_duplicate_and_erase_in_the_editor(app, settings, tmp_path):  # noqa: F811
    path = digital(tmp_path / "d.pdf")
    d = fitz.open(path)
    d.new_page()
    d.saveIncr()
    page, ed = _open(app, settings, path)
    ed._clicked(150, 150)                                               # the logo
    QTest.keyClick(ed.view.canvas, Qt.Key_C, Qt.ControlModifier)
    assert ed._clip and "Copied 1 thing" in ed.result.msg.text()
    ed.view.go(1)
    pump(app)
    QTest.keyClick(ed.view.canvas, Qt.Key_V, Qt.ControlModifier)
    assert near(px(ed.session.doc, 150, 150, 1), (255, 204, 0))
    assert isinstance(ed.sel, po.ShapeItem)
    QTest.keyClick(ed.view.canvas, Qt.Key_D, Qt.ControlModifier)        # duplicate: 12 points lower and right
    assert len([o for o in po.objects(ed.session.doc, 1) if isinstance(o, po.ShapeItem)]) == 2
    ed.view.go(0)
    pump(app)
    ed._mode(3)                                                         # Erase area
    ed._drawn(fitz.Rect(55, 590, 200, 605))
    assert "Keep this sentence" not in ed.session.doc[0].get_text() and "Erased" in ed.result.msg.text()
    ed._mode(0)
    # crop from the panel (Phase 72: four corners on the picture, then Apply – no box to draw any more)
    ed._clicked(450, 350)
    ed.i_crop.setChecked(True)
    assert ed.view.canvas.crop_quad is not None and ed.crop_box.isVisibleTo(ed)
    ed.view.canvas.crop_quad = [fitz.Point(400, 300), fitz.Point(450, 300), fitz.Point(450, 350),
                                fitz.Point(400, 350)]
    ed._apply_crop()
    [pic] = [o for o in pe.images(ed.session.doc, 0) if o.inline < 0]
    assert fitz.Rect(pic.rect) == fitz.Rect(400, 300, 450, 350) and ed.view.canvas.crop_quad is None
    page.close()


def test_a_scan_area_dragged_around_becomes_selectable(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, scan(tmp_path / "s.pdf"))
    ed._clicked(410, 380)
    assert isinstance(ed.sel, po.ScanPicture) and ed.sel.auto and ed.i_dup.isVisibleTo(ed)
    assert ed._marquee_ok(150, 200)                                     # the scan's paper: a box can start
    ed._marquee(fitz.Rect(60, 85, 420, 160))                            # around three lines of text
    assert isinstance(ed.sel, po.ScanPicture) and not ed.sel.auto
    QTest.keyClick(ed.view.canvas, Qt.Key_Delete)
    assert near(px(ed.session.doc, 150, 125), px(ed.session.doc, 60, 300), 8)
    assert "Deleted" in ed.result.msg.text()
    page.close()


# ================================================================== 68B: clean background, free fonts
def _font_bytes(family="Testvar", variable=False, style="Regular", wide=100):
    """A tiny real font (letters A and space) – a variable one has a weight axis (wider A at 900)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib.tables.TupleVariation import TupleVariation
    fb = FontBuilder(1000, isTTF=True)
    glyphs = [".notdef", "space", "A"]
    fb.setupGlyphOrder(glyphs)
    fb.setupCharacterMap({32: "space", 65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((100, 0))
    pen.lineTo((100, 700))
    pen.lineTo((100 + wide, 700))
    pen.lineTo((100 + wide, 0))
    pen.closePath()
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "space": TTGlyphPen(None).glyph(), "A": pen.glyph()})
    fb.setupHorizontalMetrics({g: (600, 0) for g in glyphs})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": style})
    fb.setupOS2()
    fb.setupPost()
    if variable:
        fb.setupFvar(axes=[("wght", 100, 400, 900, "Weight")], instances=[])
        fb.setupGvar({"A": [TupleVariation({"wght": (0, 1.0, 1.0)},
                                           [(0, 0), (0, 0), (200, 0), (200, 0), (0, 0), (0, 0), (0, 0), (0, 0)])]})
    b = io.BytesIO()
    fb.save(b)
    return b.getvalue()


def _font_server(files: dict, seen: list):
    """Google Fonts' repository, on this PC: {url path: bytes}."""
    import httpx

    def handler(request):
        seen.append(str(request.url))
        data = files.get(request.url.path)
        if data is None:
            return httpx.Response(404)
        return httpx.Response(200, content=data, headers={"content-length": str(len(data))})
    return httpx.Client(transport=httpx.MockTransport(handler))


META = '''name: "{fam}"
designer: "Someone"
license: "OFL"
fonts {{
  name: "{fam}"
  style: "normal"
  weight: 400
  filename: "{base}{reg}"
}}
fonts {{
  name: "{fam}"
  style: "normal"
  weight: 700
  filename: "{base}{bold}"
}}
'''


def test_font_names_and_what_can_be_downloaded():
    from udp import font_get as fg
    assert fg.family_name("ABCDEF+OpenSans-BoldItalic") == "Open Sans"
    assert fg.family_name("HindSiliguri-Regular") == "Hind Siliguri"
    assert fg.family_name("Roboto,Bold") == "Roboto"
    assert fg.suggestion("Calibri-Bold") == ("Carlito", "twin")
    assert fg.suggestion("ArialMT") == ("Arimo", "twin")
    assert fg.suggestion("TimesNewRomanPS-BoldMT") == ("Tinos", "twin")
    assert fg.suggestion("MyriadPro-Regular") == ("", "paid")
    assert fg.suggestion("NotoSansBengali-Regular") == ("Noto Sans Bengali", "same")
    name, fonts = fg.parse_metadata(META.format(fam="Hind Siliguri", base="HindSiliguri-", reg="Regular.ttf",
                                                bold="Bold.ttf"))
    assert name == "Hind Siliguri" and [f["weight"] for f in fonts] == [400, 700]


def test_downloading_a_free_font_static_and_variable(tmp_path, monkeypatch):
    from udp import font_get as fg
    from udp import pdf_edit as pe
    monkeypatch.setattr(pe, "font_dirs", lambda: [str(tmp_path / "fonts")])
    monkeypatch.setattr(fg, "own_dir", lambda: tmp_path / "fonts")
    (tmp_path / "fonts").mkdir()
    pre = "/google/fonts/main/"
    files = {pre + "apache/teststat/METADATA.pb": META.format(fam="Teststat", base="Teststat-", reg="Regular.ttf",
                                                              bold="Bold.ttf").encode(),
             pre + "apache/teststat/Teststat-Regular.ttf": _font_bytes("Teststat"),
             pre + "apache/teststat/Teststat-Bold.ttf": _font_bytes("Teststat", style="Bold", wide=180),
             pre + "ofl/testvar/METADATA.pb": META.format(fam="Testvar", base="Testvar", reg="[wght].ttf",
                                                          bold="[wght].ttf").encode(),
             pre + "ofl/testvar/Testvar[wght].ttf": _font_bytes("Testvar", variable=True)}
    seen = []
    got = fg.download("Teststat", client=_font_server(files, seen), folder=tmp_path / "fonts")
    assert sorted(os.path.basename(p) for p in got) == ["Teststat-Bold.ttf", "Teststat-Regular.ttf"]
    assert all(u.startswith("https://raw.githubusercontent.com/") for u in seen)
    assert seen[0].endswith("/ofl/teststat/METADATA.pb") and seen[1].endswith("/apache/teststat/METADATA.pb")
    got = fg.download("Testvar", client=_font_server(files, seen), folder=tmp_path / "fonts")
    assert sorted(os.path.basename(p) for p in got) == ["Testvar-Bold.ttf", "Testvar-Regular.ttf"]
    idx = pe.font_index()
    assert {"regular", "bold"} <= set(idx["testvar"]) and {"regular", "bold"} <= set(idx["teststat"])
    bold = fitz.Font(fontfile=idx["testvar"]["bold"])
    reg = fitz.Font(fontfile=idx["testvar"]["regular"])
    assert bold.glyph_advance(65) == reg.glyph_advance(65)            # (same advance, a heavier letter)
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.ttLib import TTFont

    def width(p):
        gs = TTFont(p).getGlyphSet()
        bp = BoundsPen(gs)
        gs["A"].draw(bp)
        return bp.bounds[2] - bp.bounds[0]
    assert width(idx["testvar"]["bold"]) > width(idx["testvar"]["regular"]) + 50
    assert pe.match_font("Testvar-Bold", bold=True).exact
    # what is refused: not a font, too big, an unknown family, a strange name
    files[pre + "ofl/junk/METADATA.pb"] = META.format(fam="Junk", base="Junk-", reg="Regular.ttf",
                                                      bold="Bold.ttf").encode()
    files[pre + "ofl/junk/Junk-Regular.ttf"] = b"<html>not a font</html>"
    with pytest.raises(fg.FontError, match="isn't a font"):
        fg.download("Junk", client=_font_server(files, seen), folder=tmp_path / "fonts")
    monkeypatch.setattr(fg, "MAX_BYTES", 100)
    with pytest.raises(fg.FontError, match="too big"):
        fg.download("Teststat", client=_font_server(files, seen), folder=tmp_path / "fonts")
    with pytest.raises(fg.FontError, match="isn't one of the free"):
        fg.download("Nothing Here", client=_font_server(files, seen), folder=tmp_path / "fonts")
    with pytest.raises(fg.FontError):
        fg.download("../../etc", client=_font_server(files, seen), folder=tmp_path / "fonts")
    with pytest.raises(fg.FontError, match="refused"):
        fg._get(_font_server(files, seen), "http://raw.githubusercontent.com/x")
    with pytest.raises(fg.FontError, match="refused"):
        fg._get(_font_server(files, seen), "https://example.com/google/fonts/x.ttf")
    fg.refresh()


def test_clean_background_on_a_scan_and_on_a_page(tmp_path):
    from udp import page_clean as pc
    from udp import scan_edit
    d = fitz.open(scan(tmp_path / "s.pdf"))
    scan_edit.save_lines(d, 0, [{"id": 1, "rect": [70, 88, 330, 104], "paper": "#edebdf", "paperv": 233,
                                 "text": "Fee of Rs 100", "size": 12}])
    assert near(px(d, 60, 300), (237, 235, 223))
    b, a = pc.preview(d, 0, 1.0)
    assert a.shape == b.shape and a[40, 40].min() > b[40, 40].min()      # the preview is lighter, page unchanged
    assert near(px(d, 60, 300), (237, 235, 223))
    assert pc.clean(d, 0, 1.0, keep_photos=True) == "scan"
    assert near(px(d, 60, 300), (255, 255, 255), 3) and near(px(d, 410, 380), (200, 161, 130), 12)
    assert len(pe.images(d, 0)) == 1                                    # (the same picture, cleaned in place)
    assert scan_edit.load(d, 0)[0]["paperv"] >= 250                      # typed text goes on white from now on
    half = fitz.open(scan(tmp_path / "s2.pdf"))
    pc.clean(half, 0, 0.5, keep_photos=False)
    v = px(half, 60, 300)
    assert 240 <= min(v) < 254
    page = fitz.open(digital(tmp_path / "d.pdf"))
    assert pc.clean(page, 0) == "page" and near(px(page, 560, 800), (255, 255, 255))
    assert "Cell text" in page[0].get_text() and len(pe.images(page, 0)) == 2
    assert pc.clean(page, 0) == ""                                     # nothing left to clean


def test_clean_background_and_the_font_offer_in_the_editor(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import font_get as fg
    from udp.gui import pdf_cleanup
    page, ed = _open(app, settings, scan(tmp_path / "s.pdf"))
    monkeypatch.setattr(pdf_cleanup.CleanDialog, "exec", lambda self: True)
    monkeypatch.setattr(pdf_cleanup.CleanDialog, "values", lambda self: (1.0, True, "all"))
    ed._clean_background()
    assert near(px(ed.session.doc, 60, 300), (255, 255, 255), 3) and "Cleaned 1 page" in ed.result.msg.text()
    ed._undo()
    assert near(px(ed.session.doc, 60, 300), (237, 235, 223))
    dlg = pdf_cleanup.CleanDialog(ed, ed.session.doc, 0)                 # the real window: a preview is drawn
    assert dlg.after.pixmap() is not None and not dlg.after.pixmap().isNull()
    # the free font: offered when the PDF's font is missing
    monkeypatch.setattr(fg, "is_installed", lambda fam: False)
    note = ed._font_offer("Calibri-Bold", "Liberation Sans")
    assert "Carlito" in note and not ed.t_getfont.isHidden() and "same letter widths as Calibri" in ed.t_getfont.text()
    ed._font_offer(None)
    assert "paid font" in ed._font_offer("MyriadPro-Regular", "Arial") and ed.t_getfont.isHidden()
    ed._font_offer("Calibri-Bold", "Liberation Sans")
    asked = []
    monkeypatch.setattr(fg, "download", lambda fam, progress=None: asked.append(fam) or ["Carlito-Regular.ttf"])
    ed._get_font()
    end = __import__("time").time() + 10
    while "is ready" not in ed.result.msg.text() and __import__("time").time() < end:
        pump(app, 0.05)
    assert asked == ["Carlito"] and "Carlito is ready" in ed.result.msg.text()
    pump(app, 1.0)
    page.close()


# (Phase 70: the ID card tests are gone with the ID card – Merge pages replaced it; see tests/test_phase70.py)
