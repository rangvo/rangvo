"""30 Dec 2026 – "Crop page" in the PDF editor: the frame on the open page, paper sizes, all pages, one Undo, the rest hidden or
taken out for good; what Rangvo keeps about a page (tables, read lines) goes along."""
import os
import time

import numpy as np
import pymupdf as fitz
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from udp import page_crop as pc
from udp import pdf_edit as pe
from udp import scan_edit as se

A5 = (419.528, 595.276)


@pytest.fixture(scope="module")
def qapp():
    """(The project's own, as in the other tests: his PC has no pytest-qt – found in the first run there, 30 Dec 2026.)"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


@pytest.fixture()
def qtbot(qapp):
    """Keeps the windows a test makes and closes them after it."""
    class Bot:
        def __init__(self):
            self.kept = []

        def addWidget(self, w):
            self.kept.append(w)
    b = Bot()
    yield b
    for w in b.kept:
        w.close()
        w.deleteLater()
    QApplication.processEvents()


def pump(s=0.05):
    end = time.time() + s
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def until(cond, t=60):
    end = time.time() + t
    while not cond() and time.time() < end:
        pump(0.05)
    return cond()


def photo(path, w=900, h=700, fmt="JPEG"):
    from PIL import Image
    y, x = np.mgrid[0:h, 0:w]
    a = np.stack([x * 200 // w + 30, y * 200 // h + 30, (x + y) % 200 + 20], 2).astype(np.uint8)
    Image.fromarray(a).save(path, fmt, quality=95)
    return str(path)


def make(path, n=1, rot=0, sizes=None):
    d = fitz.open()
    for i in range(n):
        w, h = sizes[i] if sizes else (595, 842)
        p = d.new_page(width=w, height=h)
        for k in range(10):
            p.insert_text((60, 80 + k * 50), f"P{i + 1} row{k} words in the middle END{k}", fontsize=14)
        p.set_rotation(rot)
    d.save(path)
    d.close()
    return str(path)


def pixels(page, z=1.0, clip=None):
    x = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=clip, alpha=False)
    return np.frombuffer(x.samples, np.uint8).reshape(x.height, x.width, 3).astype(int)


def everything(doc, pno=0):
    """All the letters a page holds, also those its CropBox hides."""
    d = fitz.open("pdf", doc.tobytes())
    p = d[pno]
    for k in pc.BOXES:
        d.xref_set_key(p.xref, k, "null")
    d.xref_set_key(p.xref, "MediaBox", "[-5000 -5000 9000 9000]")
    t = d[pno].get_text()
    d.close()
    return t


# ------------------------------------------------------------------ the work itself
@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize("good", [False, True])
def test_the_page_is_what_was_in_the_frame(tmp_path, rot, good):
    d = fitz.open(make(tmp_path / "a.pdf", rot=rot))
    f = fitz.Rect(50, 100, 400, 500)
    was = pixels(d[0], clip=(f * d[0].rotation_matrix).normalize())
    pc.crop_page(d, 0, f, None, good)
    now = pixels(d[0])
    assert abs(was.shape[0] - now.shape[0]) <= 1 and abs(was.shape[1] - now.shape[1]) <= 1
    h, w = min(was.shape[0], now.shape[0]) - 2, min(was.shape[1], now.shape[1]) - 2
    assert np.abs(was[2:h, 2:w] - now[2:h, 2:w]).mean() < (3 if good else 2.5)
    text = everything(d)
    assert "row1" in text and ("row9" in text) is not good
    assert pc.is_cropped(d, 0) is not good
    if not good:
        assert pc.show_whole(d, 0) and abs(d[0].rect.width * d[0].rect.height - 595 * 842) < 5
        assert "row9" in d[0].get_text()


@pytest.mark.parametrize("good", [False, True])
def test_a_real_paper_size(tmp_path, good):
    d = fitz.open(make(tmp_path / "a.pdf"))
    todo = pc.plan(d, [0], 0, pc.largest(pc.seen(d[0]), *A5), A5, True)
    pc.crop_doc(d, todo, good)
    assert d[0].rect.width == pytest.approx(A5[0], abs=0.01) and d[0].rect.height == pytest.approx(A5[1], abs=0.01)
    word = d[0].search_for("row0")[0]
    assert word.height < 16 and d[0].rect.contains(word)                 # (made smaller with its page)
    b = pe.text_blocks(d, 0)[0]
    pe.replace_text(d, b, "Changed after")
    assert "Changed after" in d[0].get_text()


def test_all_pages_keep_the_way_they_lie(tmp_path):
    d = fitz.open(make(tmp_path / "a.pdf", 3, sizes=[(595, 842), (842, 595), (1190, 1684)]))
    pc.crop_doc(d, pc.plan(d, [0, 1, 2], 0, pc.largest(pc.seen(d[0]), *A5), A5, True))
    assert [(round(p.rect.width), round(p.rect.height)) for p in d] == [(420, 595), (595, 420), (420, 595)]


def test_a_picture_crossing_the_frame_is_cut_in_its_pixels(tmp_path):
    d = fitz.open()
    p = d.new_page(width=600, height=800)
    p.insert_image(fitz.Rect(100, 100, 500, 411), filename=photo(tmp_path / "p.jpg"))
    p.insert_image(fitz.Rect(100, 600, 500, 780), filename=photo(tmp_path / "q.jpg", 400, 180))
    p.insert_text((250, 250), "OVER", fontsize=30, color=(1, 1, 1))
    f = fitz.Rect(200, 150, 450, 420)
    was = pixels(p, clip=f)
    pc.crop_page(d, 0, f, None, True)
    d = fitz.open("pdf", d.tobytes(garbage=4))
    now = pixels(d[0])
    assert np.abs(was[2:-2, 2:-2] - now[2:-2, 2:-2]).mean() < 3           # (the letters still lie over the picture)
    pics = d[0].get_images(full=True)
    assert len(pics) == 1 and pics[0][2] <= 565 and pics[0][3] <= 590 and pics[0][8] == "DCTDecode"
    stored = [x for x in range(1, d.xref_length()) if d.xref_get_key(x, "Subtype")[1] == "/Image"]
    assert len(stored) == 1                                               # (nothing of the old pictures left in the file)


def test_comments_outside_go_and_those_inside_stay_in_place(tmp_path):
    d = fitz.open(make(tmp_path / "a.pdf"))
    d[0].add_highlight_annot(d[0].search_for("row1")[0])
    d[0].add_text_annot((560, 800), "outside")
    pc.crop_page(d, 0, (40, 40, 400, 400), (396, 396), True)
    page = d[0]                                                          # (its comments live as long as it does)
    left = list(page.annots())
    assert len(left) == 1 and left[0].rect.intersects(page.search_for("row1")[0])


def test_read_lines_of_a_scan_move_with_the_page(tmp_path):
    d = fitz.open(make(tmp_path / "a.pdf"))
    line = {"id": 1, "rect": [100, 200, 300, 220], "base": 215.0, "top": 203.0, "bottom": 220.0, "size": 12.0, "gap": 3.0,
            "z": 3.0, "look": {"l": ["Arial", 12.0, 1.0, 1.0], "b": [10.0, 1.0, 1.0]}, "lim": [190.0, None], "words": [{"t": "word", "x": [100, 140], "b": 0, "k": "img", "sw": 1.0}]}
    se.save_lines(d, 0, [line])
    pc.crop_page(d, 0, (50, 100, 450, 500), None)
    ln = se.load(d, 0)[0]
    assert ln["rect"] == [50, 100, 250, 120] and ln["base"] == 115 and ln["words"][0]["x"] == [50, 90] and ln["lim"] == [90, None]
    pc.crop_page(d, 0, (0, 0, 400, 400), (200, 200))
    ln = se.load(d, 0)[0]
    assert ln["rect"] == [25, 50, 125, 60] and ln["size"] == 6 and ln["z"] == 6
    assert ln["look"] == {"l": ["Arial", 6.0, 1.0, 1.0], "b": [5.0, 1.0, 1.0]} and ln["words"][0]["sw"] == 1.0
    assert pc.show_whole(d, 0) and se.load(d, 0)[0]["rect"][0] == pytest.approx(50, abs=0.1)


def test_the_border_is_found_on_text_and_on_a_scan(tmp_path):
    d = fitz.open(make(tmp_path / "a.pdf"))
    r = pc.ink_box(d[0])
    assert 40 < r.x0 < 60 and r.y1 < 560
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1000, 1400), (238, 235, 228))
    ImageDraw.Draw(im).rectangle((300, 400, 700, 900), fill=(20, 20, 20))
    im.save(tmp_path / "s.png")
    s = fitz.open()
    s.new_page(width=1000, height=1400).insert_image(fitz.Rect(0, 0, 1000, 1400), filename=str(tmp_path / "s.png"))
    r = pc.ink_box(s[0])
    assert abs(r.x0 - 288) < 4 and abs(r.y1 - 912) < 4
    full = fitz.open("pdf", fitz.open(photo(tmp_path / "p.jpg")).convert_to_pdf())
    assert pc.ink_box(full[0]) is None                                   # (a photo that fills its page has no border)


# ------------------------------------------------------------------ in the editor
@pytest.fixture
def editor(qapp, qtbot, tmp_path):
    from udp.config import Settings
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(Settings())
    qtbot.addWidget(page)
    page.resize(1366, 768)
    page.show()
    ed = page.show_tool("edit")
    ed.got = []
    ed._run_menu = lambda m, g: ed.got.append(m)
    yield ed
    for d in ed.docs:
        d["session"].dirty = False


def pick(ed, name):
    a = next(a for a in ed.got[-1].actions() if a.text().startswith(name))
    a.trigger()
    pump()


def shape(ed, key):
    ed.pc_shape.setCurrentIndex(ed.pc_shape.findData(key))
    pump()


def test_right_click_frame_enter_and_one_undo(editor, tmp_path):
    ed = editor
    ed.open_path(make(tmp_path / "a.pdf", 3))
    pump(0.3)
    ed._menu_at(300, 700, QPoint(0, 0))
    pick(ed, "Crop page")
    c = ed.view.canvas
    assert ed._cropping and ed.pc_apply.isVisible() and ed.view.area.viewport().height() >= c.height() - 2
    shape(ed, "a5")
    assert "148 × 210" in ed.pc_size.text()
    r = c.crop_rect()
    side = fitz.Point((r.x0 + r.x1) / 2, r.y1) * c.to_disp                # the lower side dragged up: the proportions stay
    a = QPoint(round(side.x), round(side.y))
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, a)
    QTest.mouseMove(c, a - QPoint(0, 60))
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, a - QPoint(0, 60))
    n = c.crop_rect()
    assert n.height < r.height - 40 and n.width / n.height == pytest.approx(148 / 210, abs=0.002)
    assert n.y0 == pytest.approx(r.y0, abs=0.5)
    QTest.keyClick(c, Qt.Key_Return)
    pump()
    assert [round(p.rect.width) for p in ed.session.doc] == [420, 595, 595]
    assert ed.session.undo_steps() == 1 and not ed._cropping and ed.props.currentWidget() is not ed.pc_panel
    assert ed.view.zoom.currentText() == "Fit width" and ed.unsaved()
    ed._undo()
    assert round(ed.session.doc[0].rect.width) == 595
    assert sorted(os.listdir(tmp_path)) == ["a.pdf"]                     # (no new file)


def test_escape_undo_and_another_page(editor, tmp_path):
    ed = editor
    ed.open_path(make(tmp_path / "a.pdf", 3, sizes=[(595, 842), (842, 595), (595, 842)]))
    pump(0.3)
    c = ed.view.canvas
    ed.start_page_crop()
    shape(ed, "a4")
    ed.view.go(1)                                                        # the frame follows to the page looked at
    assert ed._cropping and c.crop_bounds.width > 800 and "210 × 297" in ed.pc_size.text()
    QTest.keyClick(c, Qt.Key_Escape)
    assert not ed._cropping and c.crop_quad is None and ed.session.undo_steps() == 0
    ed.start_page_crop()
    ed._undo()                                                           # Undo while the frame is there takes it away
    assert not ed._cropping and ed.session.undo_steps() == 0
    ed.start_page_crop()
    ed.pc_apply.click()                                                  # the whole page: nothing changes
    assert ed.session.undo_steps() == 0


def test_the_small_pictures_crop_the_selected_pages(editor, tmp_path):
    from PySide6.QtWidgets import QMenu
    ed = editor
    ed.open_path(make(tmp_path / "a.pdf", 4))
    pump(0.3)
    lst = ed.pages.list
    lst.clearSelection()
    for i in (1, 3):
        lst.item(i).setSelected(True)
    for more in (False, True):
        m = QMenu()
        ed.pages._fill_menu(m, more)
        assert any(a.text() == "Crop 2 pages…" for a in m.actions())
    next(a for a in m.actions() if a.text() == "Crop 2 pages…").trigger()
    pump()
    assert ed.view.pno == 1 and ed.pc_some.isChecked()
    shape(ed, "square")
    ed.pc_apply.click()
    pump()
    assert [round(p.rect.height) for p in ed.session.doc] == [842, 595, 842, 595]
    m = QMenu()
    ed.pages._fill_menu(m)
    next(a for a in m.actions() if a.text() == "Show the whole page again").trigger()
    assert [round(p.rect.height) for p in ed.session.doc] == [842] * 4 and ed.session.undo_steps() == 2


def test_a_photo_opened_alone_has_no_white_strips(editor, tmp_path):
    ed = editor
    ed.open_path(photo(tmp_path / "p.jpg"))
    assert until(lambda: ed.session is not None)
    pump(0.3)
    w, h = ed.session.doc[0].rect.width, ed.session.doc[0].rect.height
    ed._menu_at(w / 2, h / 2, QPoint(0, 0))
    assert [a.text() for a in ed.got[-1].actions()].count("Crop…") == 0
    pick(ed, "Crop page")
    shape(ed, "a4")
    ed.pc_up.click()                                                     # (a wide photo starts sideways)
    ed.pc_good.setChecked(True)
    ed.pc_apply.click()
    assert until(lambda: not ed._crop_going)
    pump()
    p = ed.session.doc[0]
    assert (round(p.rect.width), round(p.rect.height)) == (595, 842)
    a = pixels(p)
    assert max(a[0].max(axis=1).min(), a[-1].max(axis=1).min(), a[:, 0].max(axis=1).min(), a[:, -1].max(axis=1).min()) < 250
    assert ed.session.undo_steps() == 1 and ed.session.is_pdf is False
    ed._undo()
    assert round(ed.session.doc[0].rect.width) == round(w)


def test_many_pages_go_through_the_helper(editor, tmp_path, monkeypatch):
    from udp.gui import page_crop_ui as ui
    ed = editor
    ed.open_path(make(tmp_path / "a.pdf", 6))
    pump(0.3)
    monkeypatch.setattr(ui, "AWAY", 3)
    ed.start_page_crop()
    shape(ed, "letter")
    ed.pc_all.setChecked(True)
    ed.pc_apply.click()
    assert ed._crop_going and until(lambda: not ed._crop_going)
    pump()
    assert {(round(p.rect.width), round(p.rect.height)) for p in ed.session.doc} == {(612, 792)}
    assert ed.session.undo_steps() == 1
    ed._undo()
    assert round(ed.session.doc[5].rect.height) == 842


def test_own_size_in_inches(editor, tmp_path):
    ed = editor
    ed.open_path(make(tmp_path / "a.pdf"))
    pump(0.3)
    ed.start_page_crop()
    shape(ed, pc.OWN)
    ed.pc_unit.setCurrentIndex(2)
    ed.pc_w.setValue(4)
    ed.pc_h.setValue(2)
    r = ed.view.canvas.crop_rect()
    assert (round(r.width), round(r.height)) == (288, 144) and "4.00 × 2.00 in" in ed.pc_size.text()
    ed.pc_apply.click()
    pump()
    assert (round(ed.session.doc[0].rect.width), round(ed.session.doc[0].rect.height)) == (288, 144)


def test_the_words_on_the_buttons_are_short(editor):
    from PySide6.QtWidgets import QWidget
    assert all(len(w.toolTip()) <= 45 for w in editor.pc_panel.findChildren(QWidget))
