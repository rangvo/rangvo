"""Phase 94 – PDF Tools, "the user chose it, so let them delete it" (the owner's Fixes list):

* a web page saved as PDF (Chrome / Edge "Save as PDF") paints every card's shadow as a black box seen through a
  soft mask. MuPDF showed the mask's picture as a page-sized "Picture … (inline)" that covered everything, was
  picked instead of what you clicked, couldn't be deleted ("part of a group") and turned into black blocks in
  Word. It is a "Shadow / see-through box" now – picked last, deleted like any drawing, left out of Word;
* lines, frames and table borders can be selected (on the line itself), moved and deleted;
* a picture or drawing inside a group of commands is deleted by clearing just its box – no refusal;
* a picture is added without freezing the window, at full quality (a photo's own bytes); brightness, contrast,
  black & white, opacity and a frame;
* the selection is one thin line with 8 small handles; a faint outline shows what a click would pick;
* Ctrl+Z / Ctrl+Y in Comment & mark up, Fill & sign and Bookmarks, links & more."""
import os
import re
import time
import zipfile
import zlib

import pymupdf as fitz
import pytest
from PIL import Image

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import pdf_stream as ps

from .test_phase34 import _open, app, pump  # noqa: F401  (app: the shared Qt fixture)


def web_page(path, form_too=False):
    """A page like a browser's "Save as PDF": a heading with a line under it, a card whose shadow is a black box
    at 4 % seen through a luminosity soft mask holding a picture (as Skia writes it)."""
    d = fitz.open()
    pg = d.new_page(width=300, height=300)
    pg.insert_text((40, 60), "Smart Summary", fontsize=12)
    pg.insert_text((40, 100), "Please sign up to generate summary.", fontsize=9)
    img = d.get_new_xref()
    d.update_object(img, "<</Type/XObject/Subtype/Image/Width 10/Height 10/ColorSpace/DeviceGray/BitsPerComponent 8>>")
    d.update_stream(img, zlib.compress(bytes([90] * 100)), compress=False)
    d.xref_set_key(img, "Filter", "/FlateDecode")
    grp = d.get_new_xref()
    d.update_object(grp, "<</Type/XObject/Subtype/Form/BBox[0 0 300 300]/Group<</Type/Group/S/Transparency"
                         f"/CS/DeviceGray/I true>>/Resources<</XObject<</X1 {img} 0 R>>>>>>")
    d.update_stream(grp, b"q 200 0 0 150 20 30 cm /X1 Do Q")
    ga = d.get_new_xref()
    d.update_object(ga, "<</Type/ExtGState/ca .04>>")
    gs = d.get_new_xref()
    d.update_object(gs, f"<</Type/ExtGState/SMask<</Type/Mask/S/Luminosity/G {grp} 0 R>>>>")
    gn = d.get_new_xref()
    d.update_object(gn, "<</Type/ExtGState/SMask/None>>")
    kind, res = d.xref_get_key(pg.xref, "Resources")
    rx = int(res.split()[0]) if kind == "xref" else pg.xref
    d.xref_set_key(rx, "ExtGState" if kind == "xref" else "Resources/ExtGState",
                   f"<</GA {ga} 0 R/GS {gs} 0 R/GN {gn} 0 R>>")
    c = pg.get_contents()[0]
    d.update_stream(c, d.xref_stream(c) + b"\nq 0 0 0 rg /GA gs /GS gs 20 30 200 150 re f /GN gs Q\n"
                                          b"q 0 0 0 RG .8 w 40 233 m 120 233 l S Q\n")
    if form_too:                                      # a group holding a picture, a drawing and text together
        src = fitz.open()
        sp = src.new_page(width=300, height=300)
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), False)
        pix.set_rect(pix.irect, (200, 30, 30))
        sp.insert_image(fitz.Rect(30, 170, 90, 230), pixmap=pix)
        sp.draw_rect(fitz.Rect(150, 170, 250, 230), color=None, fill=(0, 0.5, 0))
        sp.insert_text((30, 260), "Kept text", fontsize=11)
        d.new_page(width=300, height=300).show_pdf_page(fitz.Rect(0, 0, 300, 300), src, 0)
    d.save(str(path))
    return str(path)


# ------------------------------------------------------------------ shadows
def test_a_web_page_shadow_is_a_shadow_not_a_picture(tmp_path):
    d = fitz.open(web_page(tmp_path / "w.pdf"))
    assert d[0].get_image_info()                                  # (MuPDF does report the mask's picture …)
    assert pe.images(d, 0) == []                                  # (… it isn't a picture on the page)
    content = ps.read(d[0], clean=False)
    soft = [p for p in content.paths if p.soft]
    assert len(soft) == 1 and soft[0].alpha == pytest.approx(0.04)
    shadow = [o for o in po.objects(d, 0) if isinstance(o, po.ShapeItem) and o.kind == "shadow"]
    assert len(shadow) == 1 and po.label(shadow[0]) == "Shadow / see-through box"
    assert fitz.Rect(shadow[0].rect) == fitz.Rect(20, 120, 220, 270)
    assert pe.hit(d, 0, 100, 150) is shadow[0]                    # (only the shadow there: it)
    po.remove(d, shadow[0])                                       # no "part of a group"
    assert not [o for o in po.objects(d, 0) if getattr(o, "kind", "") == "shadow"]
    assert "Smart Summary" in d[0].get_text()


def test_a_shadow_never_hides_the_thing_on_it(tmp_path):
    d = fitz.open(web_page(tmp_path / "w.pdf"))
    d[0].draw_rect(fitz.Rect(60, 180, 120, 220), color=None, fill=(0.9, 0.2, 0.2))
    po.forget(d)
    got = pe.hit(d, 0, 90, 200)
    assert isinstance(got, po.ShapeItem) and got.kind == "drawing"


def test_word_gets_no_black_blocks(tmp_path):
    pytest.importorskip("pdf2docx")
    from udp.pdf_convert import pdf_to_docx
    src = web_page(tmp_path / "w.pdf")
    out = pdf_to_docx(src, str(tmp_path / "w.docx"))
    xml = zipfile.ZipFile(out).read("word/document.xml").decode()
    assert "000000" not in set(re.findall(r'w:fill="([0-9A-Fa-f]{6})"', xml))
    assert "Smart Summary" in xml
    d = fitz.open(src)
    assert ps.hide_see_through(d) == 1 and ps.hide_see_through(d) == 0      # (the file itself is untouched)
    assert fitz.open(src)[0].get_image_info()


# ------------------------------------------------------------------ lines
def test_the_line_under_a_heading_can_be_selected_moved_and_deleted(tmp_path):
    d = fitz.open(web_page(tmp_path / "w.pdf"))
    line = pe.hit(d, 0, 80, 67.5)                                 # (right on the line)
    assert isinstance(line, po.ShapeItem) and line.kind == "line" and po.label(line) == "Line"
    assert po.near_line(line, 80, 69) and not po.near_line(line, 80, 80)
    assert not isinstance(pe.hit(d, 0, 60, 56), po.ShapeItem)     # (the heading's text: still the text)
    po.move(d, line, (60, 200, 140, 200))
    lines = [o for o in po.objects(d, 0) if getattr(o, "kind", "") == "line"]
    assert len(lines) == 1 and fitz.Rect(lines[0].rect).y0 == pytest.approx(200, abs=1)   # (moved – still a line)
    assert d[0].get_pixmap(dpi=144).pixel(200, 400) != (255, 255, 255)     # (it is at its new place)
    moved = pe.hit(d, 0, 100, 200)
    po.remove(d, moved)
    assert min(d[0].get_pixmap(dpi=144).pixel(200, 400)) > 245      # (only the faint shadow under it)


def test_touching_lines_are_one_thing_and_a_cell_click_is_for_the_text(tmp_path):
    d = fitz.open()
    pg = d.new_page(width=300, height=300)
    for y in (50, 70, 90):
        pg.draw_line((20, y), (220, y), width=0.6)
    for x in (20, 120, 220):
        pg.draw_line((x, 50), (x, 90), width=0.6)
    pg.insert_text((30, 64), "Cell text", fontsize=9)
    lines = [o for o in po.objects(d, 0) if getattr(o, "kind", "") == "line"]
    assert len(lines) == 1 and po.label(lines[0]) == "Table lines"
    assert isinstance(pe.hit(d, 0, 60, 60), pe.TextBlock)
    assert pe.hit(d, 0, 170, 80) is None or not (isinstance(pe.hit(d, 0, 170, 80), po.ShapeItem) and
                                                  pe.hit(d, 0, 170, 80).kind == "line")
    assert pe.hit(d, 0, 170, 70.5).kind == "line"


# ------------------------------------------------------------------ inside a group
def test_things_inside_a_group_are_listed_and_deleted_without_a_refusal(tmp_path):
    d = fitz.open(web_page(tmp_path / "w.pdf", form_too=True))
    objs = po.objects(d, 1)
    pic = next(o for o in objs if isinstance(o, pe.ImageItem))
    green = next(o for o in objs if isinstance(o, po.ShapeItem) and o.kind == "drawing")
    assert green.inner and po.label(green) == "Drawing (green)"
    po.remove(d, green)
    po.remove(d, pic)
    pix = d[1].get_pixmap()
    assert pix.pixel(200, 200) == (255, 255, 255) and pix.pixel(60, 200) == (255, 255, 255)
    assert "Kept text" in d[1].get_text()
    assert not [o for o in po.objects(d, 1) if isinstance(o, (pe.ImageItem, po.ShapeItem))]


def test_a_drawing_inside_a_group_can_be_moved(tmp_path):
    d = fitz.open(web_page(tmp_path / "w.pdf", form_too=True))
    green = next(o for o in po.objects(d, 1) if isinstance(o, po.ShapeItem) and o.kind == "drawing")
    po.move(d, green, (150, 20, 250, 80))
    pix = d[1].get_pixmap()
    assert pix.pixel(200, 200) == (255, 255, 255) and pix.pixel(200, 50)[1] > 100
    assert [po.label(o) for o in po.objects(d, 1) if isinstance(o, po.ShapeItem)] == ["Drawing (green)"]


def test_clear_area_keeps_the_text_and_the_rest_of_the_picture(tmp_path):
    d = fitz.open(web_page(tmp_path / "w.pdf", form_too=True))
    po.clear_area(d, 1, (30, 170, 60, 200), pictures=True, drawings=False)
    pix = d[1].get_pixmap()
    assert pix.pixel(40, 180) == (255, 255, 255) and pix.pixel(80, 220) == (200, 30, 30)
    assert "Kept text" in d[1].get_text()


# ------------------------------------------------------------------ pictures
def test_a_photo_goes_in_with_its_own_bytes_and_a_png_keeps_its_see_through_parts(tmp_path):
    jpg = tmp_path / "p.jpg"
    Image.new("RGB", (1200, 800), (30, 90, 200)).save(jpg, quality=93)
    pic = pe.prepare_picture(str(jpg))
    assert pic.jpeg == jpg.read_bytes() and (pic.width, pic.height) == (1200, 800)
    d = fitz.open()
    d.new_page()
    where = pe.place_picture(d, 0, (50, 50, 150, 150), pic)          # (a small box, the whole photo inside it)
    assert where.width == pytest.approx(100) and where.height == pytest.approx(100 * 800 / 1200)
    got = pe.images(d, 0)[0]
    assert (got.width, got.height) == (1200, 800)
    assert d.xref_stream_raw(got.xref) == jpg.read_bytes()          # (not decoded, not squeezed: full quality)
    png = tmp_path / "a.png"
    im = Image.new("RGBA", (300, 200), (10, 200, 30, 255))
    im.paste((250, 10, 10, 0), (0, 0, 150, 200))
    im.save(png)
    p2 = pe.prepare_picture(str(png))
    assert p2.alpha and not p2.jpeg
    pe.place_picture(d, 0, (50, 300, 350, 500), p2)
    pix = d[0].get_pixmap()
    assert pix.pixel(100, 400) == (255, 255, 255) and pix.pixel(300, 400) == (10, 200, 30)


def test_a_turned_phone_photo_is_upright(tmp_path):
    jpg = tmp_path / "turned.jpg"
    im = Image.new("RGB", (400, 200), (200, 30, 30))
    exif = im.getexif()
    exif[0x0112] = 6                                                 # (taken sideways: "turn 90°")
    im.save(jpg, exif=exif)
    pic = pe.prepare_picture(str(jpg))
    assert (pic.width, pic.height) == (200, 400) and not pic.jpeg


def test_brightness_black_and_white_opacity_and_a_frame(tmp_path):
    jpg = tmp_path / "p.jpg"
    Image.new("RGB", (400, 300), (30, 60, 200)).save(jpg)
    d = fitz.open()
    d.new_page()
    pe.place_picture(d, 0, (100, 100, 300, 250), pe.prepare_picture(str(jpg)))
    item = pe.images(d, 0)[0]
    pe.adjust_picture(d, item, brightness=1.2, gray=True, opacity=0.5, border=4)
    after = pe.images(d, 0)
    assert len(after) == 1 and (after[0].width, after[0].height) == (400, 300)      # (full size kept)
    r, g, b = d[0].get_pixmap().pixel(200, 175)
    assert r == g == b and r > 150                                   # grey, and lighter (half see-through)
    assert any(dr.get("width") == pytest.approx(4) for dr in d[0].get_drawings())   # the frame


def test_a_big_picture_is_made_ready_away_from_the_window(tmp_path):
    png = tmp_path / "big.png"
    Image.effect_noise((3000, 2000), 60).convert("RGB").save(png)
    t = time.time()
    pic = pe.prepare_picture(str(png))                               # (the slow part – done in a thread)
    slow = time.time() - t
    d = fitz.open()
    d.new_page()
    t = time.time()
    pe.place_picture(d, 0, (50, 50, 300, 200), pic)
    assert time.time() - t < max(0.25, slow / 4)                     # (the part on the window: a moment)


# ------------------------------------------------------------------ the editor
@pytest.fixture()
def editor(app, settings, tmp_path):
    page, ed = _open(app, settings, web_page(tmp_path / "w.pdf", form_too=True))
    yield page, ed
    ed.session.dirty = False
    page.close()


def test_selection_has_eight_handles_and_each_one_resizes(app, editor):
    from PySide6.QtCore import QPointF
    page, ed = editor
    c = ed.view.canvas
    line = pe.hit(ed.session.doc, 0, 80, 67.5)
    ed._select(line, apply=False)
    q = c.sel_disp()
    assert q.height() >= 8                                           # (a line: grabbed a few pixels tall)
    assert len(c._handles(q)) == 8
    top_left = c._handles(q)[0]
    assert c._handle_at(top_left) == 0 and c._handle_at(c._handles(q)[5]) == 5
    assert c._handle_at(QPointF(q.center().x(), q.center().y() + 40)) is None


def test_the_outline_shows_what_a_click_would_pick(app, editor):
    page, ed = editor
    c = ed.view.canvas
    ed._hover_pt = (80, 67.5)
    ed._show_hover()
    assert c.hover is not None and fitz.Rect(c.hover).y0 == pytest.approx(67, abs=0.5)
    ed._hover_pt = (100, 150)                                        # (only the shadow there: no outline)
    ed._show_hover()
    assert c.hover is None


def test_clicking_and_deleting_from_the_list_and_the_page_agree(app, editor):
    page, ed = editor
    ed.view.go(1)
    pump(app, 0.2)
    ed._fill_objects()
    rows = [ed.obj_list.item(i).text() for i in range(ed.obj_list.count())]
    assert "Drawing (green)" in rows
    ed._clicked(200, 200)                                            # (the green box inside the group)
    pump(app, 0.1)
    sel = [ed.obj_list.item(i).text() for i in range(ed.obj_list.count()) if ed.obj_list.item(i).isSelected()]
    assert sel == ["Drawing (green)"]
    ed._delete_selection()
    pump(app, 0.2)
    assert "part of a group" not in ed.result.msg.text() and "Deleted" in ed.result.msg.text()
    assert ed.session.doc[1].get_pixmap().pixel(200, 200) == (255, 255, 255)
    ed._undo()
    pump(app, 0.2)
    assert ed.session.doc[1].get_pixmap().pixel(200, 200) != (255, 255, 255)


def test_adding_a_picture_shows_it_is_busy_and_never_freezes(app, editor, tmp_path):
    from PySide6.QtCore import Qt
    page, ed = editor
    jpg = tmp_path / "add.jpg"
    Image.new("RGB", (900, 600), (40, 110, 200)).save(jpg)
    ed._mode(2)
    assert ed.view.canvas.cursor().shape() == Qt.CrossCursor          # (at once – before the pointer moves)
    assert "picture goes" in ed.result.msg.text()
    ed._add_picture(str(jpg), fitz.Rect(30, 200, 130, 280), 0)
    assert ed.result.prog.isVisibleTo(ed) and "Placing" in ed.result.msg.text()
    end = time.time() + 10
    while time.time() < end and not isinstance(ed.sel, pe.ImageItem):
        pump(app, 0.05)
    assert isinstance(ed.sel, pe.ImageItem) and (ed.sel.width, ed.sel.height) == (900, 600)
    assert "full quality" in ed.result.msg.text() and ed.modes.checkedId() == 0
    assert ed.session.doc.xref_stream_raw(ed.sel.xref) == jpg.read_bytes()


# ------------------------------------------------------------------ undo in the other PDF tools
def test_undo_and_redo_a_highlight_with_the_keyboard(app, settings, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from udp import pdf_review as pr
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Discard)
    d = fitz.open()
    d.new_page().insert_text((72, 100), "Highlight these words please", fontsize=14)
    d.save(str(tmp_path / "r.pdf"))
    page = PdfToolsPage(settings)
    page.resize(1300, 800)
    page.show()
    rv = page.show_tool("review")
    rv.open_path(str(tmp_path / "r.pdf"))
    pump(app, 0.3)
    rv.set_mode("highlight")
    rv._words_drawn(rv._words_of(fitz.Point(72, 95), fitz.Point(300, 95)))       # (30 Dec 2026: along the words)
    rv.set_mode("rect")
    rv._drawn(fitz.Rect(100, 300, 200, 400))
    assert len(pr.comments(rv.doc)) == 2
    rv.view.canvas.setFocus()
    QTest.keyClick(rv.view.canvas, Qt.Key_Z, Qt.ControlModifier)
    pump(app, 0.1)
    assert len(pr.comments(rv.doc)) == 1 and "Undone" in rv.result.msg.text()
    QTest.keyClick(rv.view.canvas, Qt.Key_Z, Qt.ControlModifier)
    assert len(pr.comments(rv.doc)) == 0
    QTest.keyClick(rv.view.canvas, Qt.Key_Y, Qt.ControlModifier)
    QTest.keyClick(rv.view.canvas, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
    assert len(pr.comments(rv.doc)) == 2
    rv._delete() if rv.sel_xref else None
    rv.dirty = False
    page.close()


def test_undo_in_fill_and_sign_and_bookmarks(app, settings, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMessageBox
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Discard)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Chapter one", True))
    d = fitz.open()
    d.new_page().insert_text((72, 100), "Form", fontsize=14)
    d.save(str(tmp_path / "f.pdf"))
    page = PdfToolsPage(settings)
    page.show()
    fs = page.show_tool("fillsign")
    fs.open_path(str(tmp_path / "f.pdf"))
    fs.set_mode("check")
    fs._clicked(100, 200)
    assert len(fs.items) == 1
    fs.undo()
    assert fs.items == []
    fs.redo()
    assert len(fs.items) == 1
    fs.items = []
    di = page.show_tool("docinfo")
    di.open_path(str(tmp_path / "f.pdf"))
    di._bm_add()
    assert di.toc == [[1, "Chapter one", 1]]
    di.undo()
    assert di.toc == [] and di.bm.topLevelItemCount() == 0
    di.redo()
    assert di.toc == [[1, "Chapter one", 1]]
    di.dirty = False
    page.close()
