"""Phase 133A – scanned pages edit like objects: stamps and seals are lifted, turned and deleted cleanly; text on a curve or a
slant is retyped on its curve; the typing box is as large as the print; Erase takes only the ink; blur is said only when it is
there; and the background can always be deleted. Every test does the real thing on a made-up page and looks at the pixels."""
import math
import os
import time

import cv2
import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QTextLayout
from PySide6.QtTest import QTest

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import scan_curve as sc
from udp import scan_edit as se
from udp import scan_fill as sf
from udp import scan_look as sl
from udp import text_areas as ta

from .test_phase34 import app, pump  # noqa: F401
from .test_phase80 import page  # noqa: F401
from .test_phase129 import FONTS, _languages_here, _wait, needs_ben, needs_eng  # noqa: F401

Z = 2.0                                      # the made-up scan: pixels a point
PAPER, NAVY, RED = (247, 244, 232), (32, 47, 66), (168, 38, 44)
BODY = ["The committee met on Monday to look at the plans for the hall,",
        "and everyone agreed that the roof needs some work before the",
        "winter. The money is kept aside for it now, not later in the",
        "year, and please send your share to the office by the tenth."]


def _font(size, bold=False):
    return ImageFont.truetype(os.path.join(FONTS, "Inter-SemiBold.ttf" if bold else "Inter-Regular.ttf"), size)


def _stamp(img, at, text, angle, colour=RED):
    """A stamp: a frame and a line of text, leaning."""
    f = _font(46, True)
    w = int(f.getlength(text)) + 90
    t = Image.new("L", (w + 40, 150), 0)
    d = ImageDraw.Draw(t)
    d.rounded_rectangle((8, 8, w + 30, 140), 18, outline=255, width=9)
    d.text((55, 45), text, font=f, fill=255)
    t = t.rotate(angle, Image.BICUBIC, expand=True)
    img.paste(Image.new("RGB", t.size, colour), at, t)
    return at[0], at[1], at[0] + t.width, at[1] + t.height


def _seal(img, cx, cy, r, text, colour=NAVY):
    """A round seal: two rings with a text between them, letter by letter round the upper half."""
    d = ImageDraw.Draw(img)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=colour, width=6)
    d.ellipse((cx - r + 74, cy - r + 74, cx + r - 74, cy + r - 74), outline=colour, width=5)
    f = _font(40, True)
    mid, total = r - 37, f.getlength(text)
    a = -math.pi / 2 - total / mid / 2
    for ch in text:
        w = f.getlength(ch)
        a2 = a + w / mid / 2
        g = Image.new("L", (90, 90), 0)
        ImageDraw.Draw(g).text((45, 59), ch, font=f, fill=255, anchor="ms")
        g = g.rotate(-math.degrees(a2) - 90, Image.BICUBIC)
        img.paste(Image.new("RGB", g.size, colour), (round(cx + mid * math.cos(a2) - 45), round(cy + mid * math.sin(a2) - 45)), g)
        a += w / mid


def _page(path, body=True, stamp=True, seal=True, quality=92):
    img = Image.new("RGB", (1200, 1700), PAPER)
    d = ImageDraw.Draw(img)
    if body:
        for i, t in enumerate(BODY):
            d.text((130, 640 + 56 * i), t, font=_font(32), fill=(24, 24, 26))
    where = {}
    if stamp:
        where["stamp"] = _stamp(img, (180, 1120), "APPROVED TODAY", 9)
    if seal:
        _seal(img, 600, 300, 230, "OFFICE OF THE SCHOOL")
        where["seal"] = (370, 70, 830, 530)
    d = fitz.open()
    p = d.new_page(width=1200 / Z, height=1700 / Z)
    ok, buf = cv2.imencode(".jpg", np.asarray(img)[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, quality])
    p.insert_image(p.rect, stream=buf.tobytes())
    d.save(str(path))
    return str(path), {k: fitz.Rect(*(v / Z for v in b)) for k, b in where.items()}


def _pdf(path, img):
    """A picture as a page of its own (every pixel kept)."""
    d = fitz.open()
    p = d.new_page(width=img.width / Z, height=img.height / Z)
    p.insert_image(p.rect, stream=cv2.imencode(".png", np.asarray(img)[:, :, ::-1])[1].tobytes())
    d.save(str(path))
    return str(path)


def _pix(doc, r=None, z=Z):
    p = doc[0].get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False)
    return np.frombuffer(p.samples, np.uint8).reshape(p.height, p.width, 3).astype(int)


def _is_paper(a, off=9):
    return (np.abs(a - np.array(PAPER)).max(axis=2) <= off)


def _read(path):
    d = fitz.open(path)
    res = se.recognise(path, 0, languages=["eng"])
    se.add_lines(d, 0, res)
    return d, res


@pytest.fixture(scope="module")
def letter(tmp_path_factory):
    """The page, read once: (its file with the reading in it, where things are)."""
    from udp import ocr
    f = tmp_path_factory.mktemp("letter")
    path, where = _page(f / "a.pdf")
    keep = ocr.SYSTEM_TESSDATA
    mine = os.path.join(os.environ.get("LOCALAPPDATA", ""), "UniversalDownloaderPro", "tessdata")
    ocr.SYSTEM_TESSDATA = [*keep, mine] if os.path.isdir(mine) else keep
    try:
        d, res = _read(path)
    finally:
        ocr.SYSTEM_TESSDATA = keep
    out = str(f / "read.pdf")
    d.save(out)
    return out, where, res


def _open(app, page, path, zoom=1.0):  # noqa: F811
    ed = page.show_tool("edit")
    ed.open_path(path)
    pump(app, 0.3)
    v = ed.view.zoom
    if v.findData(zoom) < 0:
        v.addItem(f"{zoom:.0%}", zoom)
    v.setCurrentIndex(v.findData(zoom))
    pump(app, 0.2)
    return ed


def _at(ed, x, y) -> QPoint:
    q = ed.view.canvas.disp(fitz.Rect(x, y, x + 0.1, y + 0.1))
    return QPoint(round(q.x()), round(q.y()))


def _drag(app, ed, a, b):  # noqa: F811
    c = ed.view.canvas
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, a)
    for k in range(1, 7):
        QTest.mouseMove(c, a + (b - a) * (k / 6))
        app.processEvents()
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, b)
    pump(app, 0.2)


# ------------------------------------------------------------------ item 3: the typing box
def _box_ink(ed):
    """Where the words of the typing box are drawn, in the canvas's pixels. (31 Dec 2026: words that weren't changed are no longer
    drawn in a font but shown with the page's own pixels, on the cover under the box: both are looked at.)"""
    e = ed.inline
    img = QImage(e.width(), e.height(), QImage.Format_RGB888)
    img.fill(0xffffffff)
    e.setCursorWidth(0)
    e.viewport().render(img, QPoint(0, 0))
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
    dark = a.reshape(img.height(), img.width(), 3).min(axis=2) < 150
    ys, xs = np.nonzero(dark)
    ys, xs = ys + e.y(), xs + e.x()
    cover, bare = ed.view.canvas.cover, ed._cover_bare
    if cover is not None and cover is not bare:
        y2, x2 = np.nonzero(_array(bare[1])[:, :, 1].astype(int) - _array(cover[1])[:, :, 1] > 70)
        ys, xs = np.r_[ys, y2 + cover[0].y()], np.r_[xs, x2 + cover[0].x()]
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


def _array(pix):
    i = pix.toImage().convertToFormat(QImage.Format_RGB888)
    return np.frombuffer(i.constBits(), np.uint8).reshape(i.height(), i.bytesPerLine())[:, :i.width() * 3].reshape(i.height(), i.width(), 3).copy()


@needs_eng
@pytest.mark.parametrize("zoom", [0.57, 1.0, 0])
def test_the_typing_box_is_as_large_as_the_print(app, page, letter, zoom):  # noqa: F811
    ed = _open(app, page, letter[0], zoom)
    z = ed.view.zoom_factor()
    for ln in [x for x in se.load(ed.session.doc, 0) if not x.get("path")]:
        b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.scan == ln["id"])
        ed._select(b, apply=False)
        ed.inline.set_box_mode(False)
        pump(app, 0.02)
        x0, _y0, x1, y1 = _box_ink(ed)
        want = (ln["words"][-1]["x"][1] - ln["words"][0]["x"][0]) * z
        assert abs((x1 - x0) - want) <= max(2.0, 0.02 * want), (b.text, x1 - x0, want)
        assert abs(x0 - ln["words"][0]["x"][0] * z) <= 2.0
        assert abs(y1 - ln["bottom"] * z) <= 0.35 * ln["size"] * z                 # (it stands on the same line)
        assert ed.view.canvas.cover is not None                                    # (the paper shows, no box of colour)
        assert abs(ed.t_size.value() - b.size) < 0.051


@needs_eng
def test_no_letter_is_cut_off_whatever_room_the_font_claims(app, page, letter, monkeypatch):  # noqa: F811
    from udp.gui import inline_fit as fit
    ed = _open(app, page, letter[0], 1.0)
    b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("and everyone"))
    real = fit.set_pitch
    got = []
    for k in (1.0, 0.55):                       # (0.55: the first line starts far above the box, as on the owner's Windows)
        monkeypatch.setattr(fit, "set_pitch", lambda e, px, k=k: real(e, px * k if px else px))
        ed._select(None, apply=False)
        ed._select(b, apply=False)
        ed.inline.set_box_mode(False)
        pump(app, 0.05)
        got.append(_box_ink(ed))
    assert ed.inline.document().documentMargin() > 2
    assert max(abs(p - q) for p, q in zip(*got)) <= 1, got
    ln = next(x for x in se.load(ed.session.doc, 0) if x["id"] == b.scan)
    assert abs(got[0][1] - ln["top"] * ed.view.zoom_factor()) <= 3                  # (as tall as the print)


@needs_eng
def test_a_longer_text_wraps_in_its_box_and_undo_goes_all_the_way_back(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("and everyone"))
    ed._select(b, apply=False)
    ed.inline.set_box_mode(False)
    pump(app, 0.05)
    size, right = ed.t_size.value(), ed.inline.geometry().right()
    cur = ed.inline.textCursor()
    cur.movePosition(cur.MoveOperation.End)
    ed.inline.setTextCursor(cur)
    for ch in " with some more words than fit on this line":
        ed.inline.insertPlainText(ch)
        app.processEvents()
    assert ed.inline.document().firstBlock().layout().lineCount() == 2
    assert ed.inline.geometry().right() <= right + 30 and ed.t_size.value() == size
    lay: QTextLayout = ed.inline.document().firstBlock().layout()
    step = lay.lineAt(1).y() + lay.lineAt(1).ascent() - lay.lineAt(0).y() - lay.lineAt(0).ascent()
    assert abs(step - 28) <= 1.2                                                   # (56 pixels at 2 a point: the page's own)
    for _ in range(80):
        ed.inline.undo()
    assert ed.inline.toPlainText() == b.text


def test_an_ordinary_paragraph_keeps_its_line_spacing(app, page, tmp_path):  # noqa: F811
    d = fitz.open()
    p = d.new_page(width=595, height=842)
    for i, t in enumerate(BODY):
        p.insert_text((72, 120 + 17 * i), t, fontname="helv", fontsize=9)           # 9 pt text at a 17 pt pitch
    d.save(str(tmp_path / "p.pdf"))
    ed = _open(app, page, str(tmp_path / "p.pdf"), 1.6)
    b = pe.text_blocks(ed.session.doc, 0)[0]
    assert len(b.lines) == 4
    ed._select(b, apply=False)
    ed.inline.set_box_mode(False)
    pump(app, 0.1)
    doc = ed.inline.document()
    feet = []
    blk = doc.firstBlock()
    while blk.isValid():
        top = doc.documentLayout().blockBoundingRect(blk).top()
        lay = blk.layout()
        feet += [ed.inline.y() + top + lay.lineAt(i).y() + lay.lineAt(i).ascent() for i in range(lay.lineCount())]
        blk = blk.next()
    assert len(feet) == 4
    assert all(abs(f - (120 + 17 * i) * 1.6) <= 2.0 for i, f in enumerate(feet)), feet


@needs_eng
def test_words_that_dont_fit_go_on_to_the_next_line_with_their_own_pixels(letter):
    d = fitz.open(letter[0])
    b = next(x for x in pe.text_blocks(d, 0) if x.text.startswith("and everyone"))
    pe.replace_text(d, b, b.text.replace("some work", "a great deal of careful work"))
    got = [x for x in pe.text_blocks(d, 0) if not x.curve]
    assert abs(got[1].size - b.size) < 0.6 and all(fitz.Rect(x.rect).x1 < 575 for x in got)
    whole = " ".join(x.text for x in got)
    assert whole == " ".join(BODY).replace("some work", "a great deal of careful work")
    assert len(d[0].get_images()) == 1                                             # (changed in the scan's own picture)


# ------------------------------------------------------------------ item 4: Erase
def test_erase_takes_the_ink_and_leaves_no_box(tmp_path):
    path, where = _page(tmp_path / "a.pdf")
    d = fitz.open(path)
    before = _pix(d)
    r = where["stamp"] + (30, 10, -90, -10)                                        # (a part of the stamp)
    po.erase_area(d, 0, tuple(r))
    now = _pix(d)
    x0, y0, x1, y1 = (int(v * Z) for v in r)
    inside = now[y0 + 3:y1 - 3, x0 + 3:x1 - 3]
    assert _is_paper(inside, 12).mean() > 0.995                                    # the ink is gone …
    assert np.abs(inside.reshape(-1, 3).mean(0) - np.array(PAPER)).max() < 1.5      # … no tint: no box can show
    rest = np.ones(now.shape[:2], bool)
    rest[y0 - 12:y1 + 12, x0 - 12:x1 + 12] = False
    assert np.abs(now - before)[rest].mean() < 0.6                                 # … and nothing else changed
    was = _is_paper(before[y0:y1, x0:x1], 4)                                       # bare paper in the area stays as it was
    assert np.abs(now[y0:y1, x0:x1] - before[y0:y1, x0:x1])[was].mean() < 1.5


@needs_eng
def test_the_brush_erases_what_it_goes_over_and_undo_brings_it_back(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    start = _pix(ed.session.doc)
    ed._mode(3)
    assert ed.props.currentIndex() == 4 and ed.view.canvas.mode == "draw"          # the box, as always
    QTest.mouseClick(ed.e_brush, Qt.LeftButton)
    assert ed.view.canvas.mode == "brush" and ed.e_size_w.isVisibleTo(ed)
    ed.e_size.setValue(26)
    y = (640 + 22) / Z
    _drag(app, ed, _at(ed, 55, y), _at(ed, 330, y))
    now = _pix(ed.session.doc)
    line = now[int((y - 9) * Z):int((y + 9) * Z)]
    assert _is_paper(line[:, 130:640], 14).mean() > 0.99
    assert (~_is_paper(line[:, 700:1080], 60)).sum() > 200                         # the rest of the line stands
    assert (~_is_paper(now[int((y + 20) * Z):int((y + 38) * Z), 130:640], 60)).sum() > 500      # and the next line
    texts = [b.text for b in pe.text_blocks(ed.session.doc, 0) if not b.curve]
    assert "committee" not in texts[0] and texts[1] == BODY[1]
    ed._undo()
    assert np.abs(_pix(ed.session.doc) - start).max() == 0


def _photo_page(path):
    rs = np.random.RandomState(5)
    a = np.zeros((1000, 900, 3), np.uint8)
    for _ in range(900):                                                           # (leaves, stones: something everywhere)
        cv2.circle(a, tuple(int(v) for v in rs.randint(0, 1000, 2)), int(rs.randint(8, 42)),
                   tuple(int(v) for v in rs.randint(20, 235, 3)), -1, cv2.LINE_AA)
    img = np.empty((1700, 1200, 3), np.uint8)
    img[:] = PAPER
    img[300:1300, 150:1050] = a
    d = fitz.open()
    p = d.new_page(width=600, height=850)
    p.insert_image(p.rect, stream=cv2.imencode(".jpg", img[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes())
    d.save(str(path))
    return str(path)


def test_without_the_model_it_says_so_and_fetches_nothing(app, page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sf, "have_runtime", lambda: True)
    monkeypatch.setattr(sf, "model_file", lambda: "")

    def no(*_a, **_k):
        raise AssertionError("downloaded without being asked")
    monkeypatch.setattr(sf, "download", no)
    ed = _open(app, page, _photo_page(tmp_path / "f.pdf"), 1.0)
    ed._mode(3)
    assert ed.e_get.isVisibleTo(ed) and str(sf.MB) in ed.e_get.text() and "isn't on this PC" in ed.e_note.text()
    ed._drawn(fitz.Rect(250, 350, 330, 420))
    assert sf.last_kind == "simple" and "better fill" in ed.result.msg.text()
    asked = []
    monkeypatch.setattr(sf, "download", lambda progress=None, stop=None: asked.append(1))
    QTest.mouseClick(ed.e_get, Qt.LeftButton)                                      # (only the button fetches it)
    end = time.time() + 5
    while not asked and time.time() < end:
        pump(app, 0.05)
    pump(app, 0.1)
    assert asked == [1]


def test_with_the_model_the_hole_in_a_photo_is_filled_in_the_background(app, page, tmp_path, monkeypatch):  # noqa: F811
    import threading
    where = []

    def model(small, m):
        where.append(threading.current_thread() is threading.main_thread())
        out = small.copy()
        out[m > 0] = (10, 200, 30)
        return out
    monkeypatch.setattr(sf, "have_runtime", lambda: True)
    monkeypatch.setattr(sf, "model_file", lambda: "here")
    monkeypatch.setattr(sf, "_run_model", model)
    ed = _open(app, page, _photo_page(tmp_path / "f.pdf"), 1.0)
    ed._mode(3)
    assert not ed.e_get.isVisibleTo(ed)
    ed._drawn(fitz.Rect(250, 350, 330, 420))
    end = time.time() + 20
    while ed._erasing and time.time() < end:
        pump(app, 0.05)
    pump(app, 0.2)
    assert where == [False] and sf.last_kind == "model"                            # (never on the window's own thread)
    mid = _pix(ed.session.doc, fitz.Rect(270, 370, 310, 400)).reshape(-1, 3).mean(0)
    assert np.abs(mid - (10, 200, 30)).max() < 12
    ed._undo()
    assert np.abs(_pix(ed.session.doc, fitz.Rect(270, 370, 310, 400)).reshape(-1, 3).mean(0) - (10, 200, 30)).max() > 25


def test_a_mark_over_a_pattern_is_painted_and_rebuilt_from_its_close_surroundings(app, page, tmp_path, monkeypatch):  # noqa: F811
    img = Image.new("RGB", (1200, 1600), PAPER)
    d = ImageDraw.Draw(img)
    for y in range(100, 1500, 20):                                                 # (a striped band, a pale mark over it)
        d.rectangle((600, y, 700, y + 9), fill=RED)
    d.ellipse((610, 770, 690, 850), fill=(236, 220, 214))
    path = _pdf(tmp_path / "m.pdf", img)
    seen = []

    def model(small, m):                                                           # (stands in for the model: paints it green)
        seen.append((small, m))
        return np.where(m[:, :, None] > 0, (0, 200, 0), small).astype(np.uint8)
    monkeypatch.setattr(sf, "_run_model", model)
    monkeypatch.setattr(sf, "model_file", lambda: "there")
    monkeypatch.setattr(sf, "have_runtime", lambda: True)
    ed = _open(app, page, path, 1.0)
    first = _pix(ed.session.doc)
    ed.e_new.click()
    ed._mode(3)
    pump(app, 0.1)
    c = ed.view.canvas
    assert c.mode == "brush" and c.painted == [] and not ed.e_go.isEnabled() and ed.e_go_w.isVisibleTo(ed.e_go_w.parentWidget())
    ed.e_size.setValue(30)
    _drag(app, ed, _at(ed, 325, 392), _at(ed, 325, 418))
    _drag(app, ed, _at(ed, 312, 405), _at(ed, 338, 405))
    assert len(c.painted) == 2 and ed.e_go.isEnabled() and np.array_equal(_pix(ed.session.doc), first)     # (nothing yet)
    ed.e_go.click()
    end = time.time() + 20
    while ed._erasing and time.time() < end:
        pump(app, 0.05)
    pump(app, 0.2)
    now = _pix(ed.session.doc)
    assert len(seen) == 1 and seen[0][1].mean() < 0.4 and c.painted == []
    assert tuple(now[810, 650] // 50) == (0, 4, 0)                                 # what was painted …
    diff = np.abs(now - first).max(axis=2) > 12
    ys, xs = np.nonzero(diff)
    assert xs.min() > 585 and xs.max() < 715 and ys.min() > 745 and ys.max() < 875        # … and nothing else
    ed._undo()
    assert np.array_equal(_pix(ed.session.doc), first)
    _drag(app, ed, _at(ed, 312, 405), _at(ed, 338, 405))
    ed.e_clear.click()
    assert c.painted == []
    ed.e_box.click()
    assert c.painted is None and c.mode == "draw"


def test_a_roughly_painted_mark_is_found_by_itself():
    img = Image.new("RGB", (900, 900), PAPER)
    d = ImageDraw.Draw(img)
    d.rectangle((420, 0, 480, 900), fill=RED)
    for y in range(10, 900, 40):
        d.ellipse((438, y, 462, y + 20), fill=(236, 200, 120))
    clean = np.asarray(img).copy()
    veil = Image.new("L", img.size, 0)
    ImageDraw.Draw(veil).polygon([(450, 380), (465, 435), (520, 450), (465, 465), (450, 520), (435, 465), (380, 450), (435, 435)], fill=255)
    a = np.asarray(veil)[:, :, None] / 255 * 0.5
    seen = (clean * (1 - a) + 255 * a).astype(np.uint8)
    paint = np.zeros((900, 900), np.uint8)
    cv2.circle(paint, (455, 445), 110, 1, -1)
    m = sf.find_mark(seen, paint)
    on_band = (np.asarray(veil) > 0) & (clean[:, :, 0] == RED[0])
    assert m is not None and m[on_band].mean() > 0.95 and m.sum() < 0.5 * paint.sum()      # the mark, not all that was painted
    assert sf.find_mark(clean, paint) is None                                      # nothing strange there: all of it is meant


def test_the_bracket_keys_change_the_brush_like_photoshop(app, page, tmp_path):  # noqa: F811
    ed = _open(app, page, _pdf(tmp_path / "k.pdf", Image.new("RGB", (600, 800), PAPER)), 1.0)
    ed.modes.button(3).click()
    ed._mode(3)
    assert not any(k.isEnabled() for k in ed._brush_keys)                          # (the box has no size)
    ed.e_brush.click()
    assert all(k.isEnabled() for k in ed._brush_keys)
    ed.e_size.setValue(9)
    sizes = []
    for up in (True, True, True, False, False, False):
        ed._brush_keys[up].activated.emit()
        sizes.append(ed.e_size.value())
    assert sizes == [10, 15, 20, 15, 10, 9] and ed.view.canvas.brush == 9
    ed._mode(0)
    assert not any(k.isEnabled() for k in ed._brush_keys)                          # (typed as letters everywhere else)


def test_a_png_with_a_layer_that_hides_nothing_is_changed_in_its_own_pixels(tmp_path):
    """The owner opens his PNG itself: every edit became a patch, with a dotted line round it."""
    img = Image.new("RGB", (900, 1200), PAPER)
    ImageDraw.Draw(img).rectangle((300, 500, 420, 560), fill=NAVY)
    for solid in (True, False):
        layer = np.full((1200, 900), 255, np.uint8)
        if not solid:
            layer[900:1000, 100:300] = 0
        f = str(tmp_path / f"a{solid}.png")
        Image.fromarray(np.dstack([np.asarray(img), layer])).save(f)
        d = fitz.open("pdf", fitz.open(f).convert_to_pdf())
        w = d[0].rect.width / 900
        assert d[0].get_images()[0][1] != 0                                        # (it does carry a layer)
        before = _pix(d)
        po.erase_area(d, 0, fitz.Rect(280 * w, 480 * w, 440 * w, 580 * w))
        assert len(d[0].get_images()) == (1 if solid else 2)
        now = _pix(d)
        diff = np.abs(now - before).max(axis=2) > 6
        ys, xs = np.nonzero(diff)
        k = now.shape[1] / 900
        assert xs.min() > 294 * k and xs.max() < 426 * k and ys.min() > 494 * k and ys.max() < 566 * k     # no line round it
        assert _is_paper(now[int(505 * k):int(555 * k), int(305 * k):int(415 * k)], 8).mean() > 0.99


def test_the_model_in_the_models_folder_is_found(tmp_path, monkeypatch):
    from udp import tools
    (tmp_path / "models").mkdir()
    (tmp_path / "desktop_app").mkdir()
    f = tmp_path / "models" / sf.MODEL
    f.write_bytes(b"x" * 100)
    monkeypatch.setattr(sf, "SIZE", 100)
    monkeypatch.setattr(sf, "have_model", lambda: False)
    monkeypatch.setattr(tools, "app_root", lambda: tmp_path / "desktop_app")
    assert sf.model_file() == ""                                                   # (a test's own data folder: only that)
    monkeypatch.delenv("UDP_DATA_DIR", raising=False)
    assert sf.model_file() == str(f)


# ------------------------------------------------------------------ item 1: stamps and seals are objects
def _things(d):
    return [o for o in po.scan_pictures(d, 0) if o.thing is not None]


def test_a_stamp_is_lifted_by_its_outline_and_leaves_clean_paper(tmp_path):
    path, where = _page(tmp_path / "a.pdf")
    d = fitz.open(path)
    got = _things(d)
    assert len(got) == 2 and sorted(po.label(o) for o in got) == ["Red stamp", "Round blue stamp"]      # the stamp, the seal – no line of text
    st = max(got, key=lambda o: o.rect[1])
    assert max(abs(a - b) for a, b in zip(st.rect, where["stamp"])) < 8
    to = fitz.Rect(st.rect) + (180, -10, 180, -10)
    po.move(d, st, to)
    old = _pix(d, fitz.Rect(where["stamp"].x0 - 6, where["stamp"].y0 - 6, to.x0 - 4, where["stamp"].y1 + 6))
    assert _is_paper(old, 12).mean() > 0.998                                       # no mark left where it stood
    im = pe.images(d, 0)[-1]
    a = np.asarray(po._pil_of(d, im.xref).convert("RGBA")).astype(int)
    clear = a[:, :, 3] < 10
    assert 0.55 < clear.mean() < 0.95                                              # see-through but for its ink …
    solid = a[:, :, :3][a[:, :, 3] > 200]
    assert np.abs(np.median(solid, axis=0) - RED).max() < 25                       # … which is the stamp's
    assert not _is_paper(solid[None], 40).any()                                    # and no paper goes along


@needs_eng
def test_a_stamp_is_dragged_turned_and_deleted_with_the_mouse(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    first = _pix(ed.session.doc)
    c, r = ed.view.canvas, letter[1]["stamp"]
    mid = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, _at(ed, *mid))
    assert isinstance(ed.sel, po.ScanPicture) and ed.sel.thing is not None and c.turnable
    end = time.time() + 10
    while c.look is None and time.time() < end:
        pump(app, 0.05)
    assert c.look is not None                                                      # (cut out meanwhile: seen while it is dragged)
    _drag(app, ed, _at(ed, *mid), _at(ed, mid[0] + 150, mid[1] - 20))
    assert isinstance(ed.sel, pe.ImageItem) and abs(ed.sel.rect[0] - r.x0 - 150) < 9     # (the frame starts a little inside)
    w, h = fitz.Rect(ed.sel.rect).width, fitz.Rect(ed.sel.rect).height
    a = c._turn_at(c.sel_disp()).toPoint()
    mid2 = c.sel_disp().center().toPoint()
    _drag(app, ed, a, mid2 + QPoint(mid2.y() - a.y(), 0))                          # (the round handle a quarter round)
    assert abs(po.picture_angle(ed.session.doc, ed.sel) - 90) < 2 and abs(ed.i_angle.value() - 90) < 2
    assert abs(fitz.Rect(ed.sel.rect).width - h) < 6 and abs(fitz.Rect(ed.sel.rect).height - w) < 6
    assert any("APPROVED" in b.text for b in pe.text_blocks(ed.session.doc, 0) if b.curve)      # its text went with it
    ed._delete_selection()
    assert len(pe.images(ed.session.doc, 0)) == 1
    assert not any("APPROVED" in b.text for b in pe.text_blocks(ed.session.doc, 0) if b.curve)
    for _ in range(3):
        ed._undo()
    assert np.abs(_pix(ed.session.doc) - first).max() == 0                         # Undo works for every action


def test_turning_many_times_never_blurs(tmp_path):
    path, _w = _page(tmp_path / "a.pdf", seal=False)
    d = fitz.open(path)
    st = _things(d)[0]
    po.move(d, st, st.rect)
    it = pe.images(d, 0)[-1]
    was, box = np.asarray(po._pil_of(d, it.xref).convert("RGBA")).astype(int), fitz.Rect(it.rect)
    for _ in range(6):
        po.rotate_picture(d, it, 15)
        it = pe.images(d, 0)[-1]
    assert abs(po.picture_angle(d, it) - 90) < 0.01
    po.move(d, it, fitz.Rect(it.rect) + (5, 5, 5, 5))                              # (moved between: it still knows)
    po.rotate_picture(d, pe.images(d, 0)[-1], -90)
    it = pe.images(d, 0)[-1]
    now = np.asarray(po._pil_of(d, it.xref).convert("RGBA")).astype(int)
    assert now.shape == was.shape and np.abs(now[:, :, 3] - was[:, :, 3]).max() <= 2
    now, was = (a[:, :, :3] * (a[:, :, 3:] / 255) for a in (now, was))              # (what is seen: a hidden pixel has no colour)
    assert np.abs(now - was).max() <= 2
    assert abs(fitz.Rect(it.rect).width - box.width) < 0.6


def test_a_dragged_box_can_be_lifted_as_an_object(app, page, tmp_path):  # noqa: F811
    path, where = _page(tmp_path / "a.pdf", seal=False)
    ed = _open(app, page, path, 1.0)
    r = where["stamp"]
    part = fitz.Rect(r.x0 + 24, r.y0 + 38, r.x0 + 150, r.y1 - 28)                  # (the word, not the frame)
    ed._select(po.ScanPicture(0, tuple(part), auto=False), apply=False)
    assert ed.i_lift.isVisibleTo(ed)
    QTest.mouseClick(ed.i_lift, Qt.LeftButton)
    pump(app, 0.1)
    assert isinstance(ed.sel, pe.ImageItem)
    a = np.asarray(po._pil_of(ed.session.doc, ed.sel.xref).convert("RGBA")).astype(int)
    assert (a[:, :, 3] < 10).mean() > 0.4                                          # (only its ink)
    ed._delete_selection()
    assert _is_paper(_pix(ed.session.doc, part + (4, 4, -4, -4)), 14).mean() > 0.98


# ------------------------------------------------------------------ item 2: text on a curve or a slant
def test_a_strip_unrolled_and_rolled_back_changes_only_what_was_changed():
    rs = np.random.RandomState(1)
    img = cv2.GaussianBlur((rs.rand(500, 600, 3) * 255).astype(np.uint8), (0, 0), 6)
    t = np.linspace(math.pi, 2 * math.pi, 90)
    path = sc.Path(np.stack([300 + 180 * np.cos(t), 330 + 180 * np.sin(t)], 1), 50)
    was = sc.unroll(img, path, 2.0)
    assert was.shape[:2] == (100, round(path.length * 2))
    assert np.array_equal(sc.roll_back(img, path, was, was, 2.0), img)
    now = was.copy()
    now[30:70, 500:620] = (250, 0, 0)
    out = sc.roll_back(img, path, was, now, 2.0)
    hit = np.abs(out.astype(int) - img).max(axis=2) > 40
    ys, xs = np.nonzero(hit)
    s = (500 + 620) / 4 / 180                                                      # (where that is along the arc)
    assert abs(xs.mean() - (300 - 180 * math.cos(s))) < 6 and abs(ys.mean() - (330 - 180 * math.sin(s))) < 6
    assert 900 < hit.sum() < 1500


@needs_eng
def test_the_text_of_a_leaning_stamp_and_a_round_seal_is_read_and_retyped_in_its_shape(letter):
    d = fitz.open(letter[0])
    bent = {b.text: b for b in pe.text_blocks(d, 0) if b.curve}
    assert set(bent) == {"APPROVED TODAY", "OFFICE OF THE SCHOOL"}, set(bent)
    assert [b.text for b in pe.text_blocks(d, 0) if not b.curve] == BODY            # (the straight lines as before)
    first = _pix(d)
    pe.replace_text(d, bent["APPROVED TODAY"], "REJECTED TODAY")
    pe.replace_text(d, bent["OFFICE OF THE SCHOOL"], "OFFICE OF THE COLLEGE")
    now = _pix(d)
    # the page is changed only where those letters are
    diff = np.abs(now - first).max(axis=2) > 60
    r = letter[1]["stamp"]
    diff[int(r.y0 * Z) - 4:int(r.y1 * Z) + 4, int(r.x0 * Z) - 4:int(r.x1 * Z) + 4] = False
    y, x = np.nonzero(diff)
    far = np.hypot(x - 600, y - 300)
    assert len(x) > 300 and (np.abs(far - 193) < 34).all()                          # between the two rings, nowhere else
    assert len(d[0].get_images()) == 1
    # and it says that: the page read again from its pixels
    p = d.tobytes()
    d2 = fitz.open("pdf", p)
    d2.save(letter[0] + ".again.pdf")
    res = se.recognise(letter[0] + ".again.pdf", 0, languages=["eng"])
    got = {" ".join(w["t"] for w in ln["words"]) for ln in res["curved"]}
    assert got == {"REJECTED TODAY", "OFFICE OF THE COLLEGE"}, got


@needs_eng
def test_the_curved_texts_read_beside_the_page_are_the_same(tmp_path, monkeypatch):
    path = str(_page(tmp_path / "b.pdf")[0])
    got = []
    for n in (1, 4):                                                               # (one after the other / in a helper process)
        monkeypatch.setattr(se, "HELPERS", n)
        got.append(se.recognise(path, 0, languages=["eng"])["curved"])
    assert len(got[0]) == 2 and [[w["t"] for w in ln["words"]] for ln in got[0]] == [[w["t"] for w in ln["words"]] for ln in got[1]]
    monkeypatch.setattr(se, "_mend", lambda *a, **k: (_ for _ in ()).throw(InterruptedError("stopped")))
    with pytest.raises(InterruptedError):                                          # stopped half-way: nothing is left behind
        se.recognise(path, 0, languages=["eng"])
    assert not list(tmp_path.glob("*.npy"))


def test_a_woven_border_is_no_text():
    rgb = np.full((700, 2400, 3), 245, np.uint8)
    rgb[100:150] = (130, 40, 40)
    for x in range(10, 2390, 34):                                                  # a motif over and over, on a filled band
        cv2.ellipse(rgb, (x, 125), (10, 15), 0, 0, 360, (225, 200, 150), 3)
        cv2.line(rgb, (x + 17, 112), (x + 17, 138), (225, 200, 150), 3)
    img = Image.fromarray(rgb)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 300, 2400, 380), fill=(32, 60, 96))
    d.text((60, 310), "Light words on a dark band are text all the same", font=_font(46), fill="white")
    d.text((60, 500), "no no no no no no no no no no no no", font=_font(46), fill="black")
    rgb = np.asarray(img)
    assert ta._is_border(rgb, (300, 98, 1500, 152)) and ta._is_border(rgb, (20, 95, 500, 150))
    assert not ta._is_border(rgb, (55, 305, 1150, 370)) and not ta._is_border(rgb, (55, 495, 900, 560))


@needs_eng
def test_a_text_too_long_for_its_curve_gets_narrower_and_then_says_so(letter):
    d = fitz.open(letter[0])
    b = next(x for x in pe.text_blocks(d, 0) if x.curve and x.text.startswith("APPROVED"))
    ln = next(x for x in se.load(d, 0) if x["id"] == b.scan)
    long_ = sc._path_of(ln).length
    pe.replace_text(d, b, "APPROVED THIS MONDAY")
    now = next(x for x in se.load(d, 0) if x["id"] == b.scan)
    assert now["words"][-1]["x"][1] - now["words"][0]["x"][0] < long_ and [w["t"] for w in now["words"]][1:] == ["THIS", "MONDAY"]
    was = _pix(d)
    b = next(x for x in pe.text_blocks(d, 0) if x.scan == b.scan)
    with pytest.raises(ValueError, match="too long for this curve"):
        pe.replace_text(d, b, "APPROVED BY EVERYBODY WHO CAME TO THE MEETING ON MONDAY")
    assert np.array_equal(_pix(d), was)


@needs_eng
def test_a_text_that_cant_be_read_is_never_made_up(letter, tmp_path, monkeypatch):
    real = sc.read
    monkeypatch.setattr(se, "HELPERS", 1)                                          # (read here, where it is patched)
    monkeypatch.setattr(sc, "read", lambda *a, **k: [dict(g, sure=False) for g in real(*a, **k)])
    d, res = _read(_page(tmp_path / "u.pdf", seal=False)[0])
    assert len(res["curved"]) == 1 and res["curved"][0]["unsure"]
    b = next(x for x in pe.text_blocks(d, 0) if x.curve)
    assert b.unsure and b.text == ""                                               # nothing guessed …
    assert "couldn't be read" in po.label(b) and "couldn't be read" in po.label(po.CurveText(0, b.rect, b))    # … and said there
    pe.replace_text(d, b, "SEEN AND SIGNED")
    b = next(x for x in pe.text_blocks(d, 0) if x.curve)
    assert b.text == "SEEN AND SIGNED" and not b.unsure


@needs_eng
def test_a_double_click_opens_the_text_on_a_stamp_and_shows_it_on_the_curve(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    c, r = ed.view.canvas, letter[1]["stamp"]
    rows = [po.label(o) for o in ed._objs]
    assert any(t.startswith("↳ Text: APPROVED") for t in rows)
    p = _at(ed, (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, p)
    assert isinstance(ed.sel, po.ScanPicture)                                      # one click: the stamp
    QTest.mouseDClick(c, Qt.LeftButton, Qt.NoModifier, p)
    pump(app, 0.1)
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.curve and ed.t_text.toPlainText() == "APPROVED TODAY"
    assert c.cover is None
    ed.t_text.setPlainText("REFUSED TODAY")
    pump(app, 0.1)
    assert c.cover is not None and not ed.inline.isVisible()                       # seen on its curve while typing
    QTest.keyClick(ed.t_text, Qt.Key_Return)
    pump(app, 0.1)
    assert any(b.text == "REFUSED TODAY" for b in pe.text_blocks(ed.session.doc, 0))
    ed._undo()
    assert any(b.text == "APPROVED TODAY" for b in pe.text_blocks(ed.session.doc, 0))


@needs_eng
def test_two_clicks_soon_after_each_other_open_the_text_on_a_stamp_too(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    c, r = ed.view.canvas, letter[1]["stamp"]
    p = _at(ed, (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, p)
    c._let_go = (time.monotonic() - 5, c._let_go[1])                               # (long after: it only selects)
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, p)
    assert isinstance(ed.sel, po.ScanPicture)
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, p)
    assert isinstance(ed.sel, pe.TextBlock) and ed.t_text.toPlainText() == "APPROVED TODAY"


def test_a_narrow_cut_filed_under_the_wide_family_is_found(tmp_path, monkeypatch):
    from fontTools.ttLib import TTFont
    d = tmp_path / "fonts"
    d.mkdir()
    for file, cut in (("Inter-Regular.ttf", "Regular"), ("Inter-Bold.ttf", "Bold")):     # (named as Windows' Arial Narrow is)
        t = TTFont(os.path.join(FONTS, file))
        names = t["name"]
        for i, v in ((1, "Testal Narrow"), (2, cut), (16, "Testal"), (17, "Narrow" if cut == "Regular" else "Narrow Bold")):
            names.setName(v, i, 3, 1, 0x409)
            names.setName(v, i, 1, 0, 0)
        t.save(str(d / f"n{cut}.ttf"))
    monkeypatch.setattr(pe, "font_dirs", lambda: [str(d)])
    monkeypatch.setattr(pe.paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(pe, "_index", None)
    monkeypatch.setattr(pe, "_ps_index", pe._ps_index)
    ch = pe.match_font("Testal Narrow", True, False, family="Testal Narrow")
    assert ch.name == "Testal Narrow" and ch.path.endswith("nBold.ttf") and ch.exact


@needs_eng
def test_narrow_capitals_are_no_typewriter(letter):
    for ln in se.load(fitz.open(letter[0]), 0):
        assert not (ln.get("flat") or ln).get("mono"), ln


@needs_eng
def test_the_text_on_a_moved_and_turned_stamp_stays_editable(letter):
    d = fitz.open(letter[0])
    st = max(_things(d), key=lambda o: o.rect[1])
    po.move(d, st, fitz.Rect(st.rect) + (120, 40, 120, 40))
    po.rotate_picture(d, pe.images(d, 0)[-1], 30)
    b = next(x for x in pe.text_blocks(d, 0) if x.curve and x.text == "APPROVED TODAY")
    q = sc._path_of(next(x for x in se.load(d, 0) if x["id"] == b.scan))
    v = q.pts[-1] - q.pts[0]
    assert abs(math.degrees(math.atan2(v[1], v[0])) - (30 - 9)) < 2                 # (it leans as the stamp does)
    pe.replace_text(d, b, "REJECTED TODAY")
    assert len(pe.images(d, 0)) == 2
    im = pe.images(d, 0)[-1]
    a = np.asarray(po._pil_of(d, im.xref).convert("RGBA"))
    assert (a[:, :, 3] < 10).mean() > 0.6                                          # still see-through
    assert any(x.text == "REJECTED TODAY" for x in pe.text_blocks(d, 0))


# ------------------------------------------------------------------ item 5: blur only when there is
@needs_eng
def test_blur_is_said_only_when_the_page_is_blurry(app, page, tmp_path):  # noqa: F811
    path, _w = _page(tmp_path / "sharp.pdf", stamp=False, seal=False)
    said = []
    se.recognise(path, 0, languages=["eng"], progress=lambda f, label="": said.append(label))
    assert not any("blur" in s for s in said)
    ed = _open(app, page, path)
    ed._read_scan(None)
    assert ed.result.msg.text() == "Reading the text…"
    _wait(app, ed)
    assert "blur" not in ed.result.msg.text() and "Found 4 line(s)" in ed.result.msg.text()
    img = np.empty((1700, 1200, 3), np.uint8)
    img[:] = PAPER
    im = Image.fromarray(img)
    for i, t in enumerate(BODY):
        ImageDraw.Draw(im).text((130, 640 + 56 * i), t, font=_font(32), fill=(24, 24, 26))
    soft = cv2.GaussianBlur(np.asarray(im), (0, 0), 4.0)
    d = fitz.open()
    p = d.new_page(width=600, height=850)
    p.insert_image(p.rect, stream=cv2.imencode(".jpg", soft[:, :, ::-1])[1].tobytes())
    d.save(str(tmp_path / "soft.pdf"))
    said.clear()
    res = se.recognise(str(tmp_path / "soft.pdf"), 0, languages=["eng"], progress=lambda f, label="": said.append(label))
    assert res["sharpness"] < se.BLURRED and any("blurry" in s for s in said)


# ------------------------------------------------------------------ the background goes whatever lies on it
@pytest.mark.parametrize("case", ["plain", "a stamp was moved", "used on two pages", "a picture on top"])
def test_the_background_can_always_be_deleted(app, page, tmp_path, case):  # noqa: F811
    path, where = _page(tmp_path / "a.pdf")
    d = fitz.open(path)
    if case == "a stamp was moved":
        st = max(_things(d), key=lambda o: o.rect[1])
        po.move(d, st, fitz.Rect(st.rect) + (150, 0, 150, 0))
    elif case == "used on two pages":
        d.fullcopy_page(0)
    elif case == "a picture on top":
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), 0)
        pix.set_rect(pix.irect, (0, 160, 0))
        d[0].insert_image(fitz.Rect(480, 700, 540, 760), pixmap=pix)
    f = str(tmp_path / "b.pdf")
    d.save(f)
    ed = _open(app, page, f)
    paper = next(o for o in po.objects(ed.session.doc, 0) if isinstance(o, po.ScanPaper))
    ed._select(paper, apply=False)
    ed._delete_selection()
    pump(app, 0.1)
    now = _pix(ed.session.doc)
    assert (now[1540:1650, 100:1100] == 255).all(axis=2).mean() > 0.995, ed.result.msg.text()      # white paper
    line = now[640:850, 130:1100]
    assert (line.max(axis=2) < 110).sum() > 4000                                   # the writing stays
    if case == "a picture on top":
        assert np.abs(now[1420, 1020] - (0, 160, 0)).max() < 12
    if case == "used on two pages":                                                # (the other page keeps its paper)
        p = ed.session.doc[1].get_pixmap(matrix=fitz.Matrix(1, 1))
        assert np.abs(np.array(p.pixel(300, 800)) - np.array(PAPER)).max() < 8
    ed._undo()
    assert _is_paper(_pix(ed.session.doc)[1540:1650, 100:1100], 8).mean() > 0.99


# ------------------------------------------------------------------ everything that isn't text
def _framed_page(path):
    """A page with a border, a corner ornament, a ruled line under a heading, a frame round a text, and the four body lines."""
    img = Image.new("RGB", (1200, 1600), PAPER)
    d = ImageDraw.Draw(img)
    d.rectangle((40, 40, 1160, 1560), outline=NAVY, width=16)
    for k in range(4):
        d.arc((120 + 14 * k, 120 + 14 * k, 260 - 10 * k, 260 - 10 * k), 20 * k, 300, fill=(170, 120, 60), width=7)
    d.line((300, 420, 900, 420), fill=(170, 120, 60), width=4)
    for i, t in enumerate(BODY):
        d.text((130, 700 + 56 * i), t, font=_font(32), fill=(20, 20, 20))
    d.rounded_rectangle((240, 1250, 960, 1340), 24, outline=RED, width=5)
    d.text((290, 1275), "Please keep this note with you", font=_font(34), fill=(20, 20, 20))
    return _pdf(path, img)


@needs_eng
def test_everything_that_isnt_text_is_an_object_and_leaves_clean_paper(app, page, tmp_path):  # noqa: F811
    path = _framed_page(tmp_path / "e.pdf")
    d, _res = _read(path)
    names = sorted(po.label(o) for o in po.objects(d, 0) if po.is_part(o))
    assert names == ["Gold line", "Ornament", "Page border"], names       # (31 Dec 2026: names that say what it is)
    assert isinstance(pe.hit(d, 0, 300, 626), po.ScanPicture)                      # (the red frame: like a stamp)
    first = _pix(d)
    parts = {o.thing.name: o for o in po.objects(d, 0) if po.is_part(o)}
    for name, at in (("Page border", (24, 400)), ("Gold line", (300, 210)), ("Ornament", (95, 63))):
        assert getattr(pe.hit(d, 0, *at), "thing", None) is parts[name].thing, name      # (each one clicked on its ink)
    assert isinstance(pe.hit(d, 0, 200, 358), pe.TextBlock)
    assert not po.is_part(pe.hit(d, 0, 300, 550))                                  # (bare paper inside the border isn't the border)
    for name in ("Gold line", "Ornament", "Page border"):
        o = next(o for o in po.objects(d, 0) if po.is_part(o) and o.thing.name == name)
        po.remove(d, o)
    now = _pix(d)
    assert _is_paper(now[100:300, 100:300], 10).mean() > 0.999 and _is_paper(now[400:440, 200:1000], 10).mean() > 0.999
    assert _is_paper(now[30:70, 60:1140], 10).mean() > 0.999
    assert np.abs(now[690:930, 100:1100] - first[690:930, 100:1100]).max() < 12     # the text is untouched
    out = str(tmp_path / "e2.pdf")
    d2, _r = _read(path)
    d2.save(out)
    ed = _open(app, page, out, 1.0)
    c = ed.view.canvas
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, _at(ed, 24, 400))
    assert po.is_part(ed.sel) and ed.sel.thing.name == "Page border"
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, _at(ed, 200, 358))           # (its box is the page: what is inside is free)
    pump(app, 0.1)
    assert isinstance(ed.sel, pe.TextBlock)


def test_an_unread_page_offers_no_text_as_an_ornament(tmp_path):
    d = fitz.open(_framed_page(tmp_path / "u.pdf"))
    for o in po.objects(d, 0):
        if po.is_part(o):
            r = fitz.Rect(o.rect)
            assert o.thing.name == "Page border" or not (r & fitz.Rect(60, 340, 560, 470)).get_area(), (po.label(o), r)


def _corner_page(path):
    """A border with a thin inner line, and in a corner – in the track of that line – a gold ornament with a dark outline."""
    img = Image.new("RGB", (1200, 1600), PAPER)
    d = ImageDraw.Draw(img)
    gold, dark = (200, 160, 100), (40, 40, 46)
    d.rectangle((40, 40, 1160, 1560), outline=(130, 40, 44), width=34)
    d.line((1106, 100, 1106, 1300), fill=gold, width=5)                            # (the inner line ends at the ornament)
    d.line((94, 100, 94, 1500), fill=gold, width=5)
    for k in range(5):                                                             # (leaves, close together)
        d.ellipse((950 + 32 * k, 1420 - 26 * k, 980 + 32 * k, 1450), fill=gold, outline=dark, width=4)
    return _pdf(path, img), gold


def test_an_ornament_keeps_its_colour_and_the_line_beside_it_stays(tmp_path, monkeypatch):
    monkeypatch.setattr("udp.scan_objects.find", lambda *a, **k: [])                # (these few leaves could be a stamp, too)
    path, gold = _corner_page(tmp_path / "o.pdf")
    d = fitz.open(path)
    first = _pix(d)
    orn = [o for o in po.objects(d, 0) if po.is_part(o) and o.thing.name == "Ornament"]
    assert len(orn) == 1 and abs(orn[0].rect[2] - 554.5) < 3, [tuple(o.rect) for o in orn]          # (its whole width)
    po.move(d, orn[0], fitz.Rect(orn[0].rect) + (-300, -300, -300, -300))
    now = _pix(d)
    inside = now[1408 - 600 - 12:1408 - 600 + 12, 1029 - 600 - 3:1029 - 600 + 3]
    assert np.abs(inside - np.array(gold)).max() < 14                              # (it was see-through but for its outline)
    assert np.abs(now[110:1280, 1090:1165] - first[110:1280, 1090:1165]).max() < 14                  # border and line: untouched
    assert _is_paper(now[1330:1500, 950:1115], 10).mean() > 0.995                   # and nothing of it stays behind


@needs_ben
def test_a_word_the_page_reading_missed_is_read_in_its_own_language(monkeypatch):
    """"বাউটি" on the owner's letter: read again with English first it became "i" and stayed a picture."""
    img = Image.new("L", (900, 300), 244)
    d = ImageDraw.Draw(img)
    d.rectangle((100, 100, 340, 110), fill=10)                                      # (letters that hang from a top line)
    for x in (110, 170, 230, 300):
        d.rectangle((x, 110, x + 9, 160), fill=10)
    d.text((100, 200), "Department", font=_font(50), fill=10)
    asked = []

    def alone(gray, box, langs, tess, part=False):
        asked.append((box[1], list(langs)))
        word = "বাউটি" if langs[0] == "ben" else "i"
        return [(box[0], box[1], box[2], box[3], word)]
    monkeypatch.setattr(se, "_read_alone", alone)
    found = ta.Found([(95, 90, 345, 170), (95, 195, 400, 262)])
    out = se._mend(np.asarray(img), found, [], ["eng", "ben"], "")
    assert asked[0] == (90, ["ben", "eng"]) and (195, ["eng", "ben"]) in asked, asked
    assert "বাউটি" in [w[4] for w in out]


# ------------------------------------------------------------------ several things at once
@needs_eng
def test_several_things_move_as_one_and_a_group_survives_undo(app, page, tmp_path, monkeypatch):  # noqa: F811
    img = Image.new("RGB", (1200, 1600), PAPER)
    d = ImageDraw.Draw(img)
    for i, t in enumerate(BODY):
        d.text((130, 200 + 56 * i), t, font=_font(32), fill=(20, 20, 20))
    _stamp(img, (520, 760), "APPROVED TODAY", 9)
    d.line((560, 1060, 1000, 1060), fill=(170, 120, 60), width=4)
    d.text((600, 1090), "The Head of the School", font=_font(34), fill=(20, 20, 20))
    d.text((610, 1144), "Office number 12 | Room 4", font=_font(30), fill=(20, 20, 20))
    doc, _r = _read(_pdf(tmp_path / "g.pdf", img))
    out = str(tmp_path / "g2.pdf")
    doc.save(out)
    ed = _open(app, page, out, 1.0)
    c = ed.view.canvas
    first = _pix(ed.session.doc)

    def drag(a, b, mods=Qt.NoModifier):
        a, b = _at(ed, *a), _at(ed, *b)
        QTest.mousePress(c, Qt.LeftButton, mods, a)
        for k in range(1, 6):
            QTest.mouseMove(c, a + (b - a) * (k / 5))
        QTest.mouseRelease(c, Qt.LeftButton, mods, b)
        pump(app, 0.05)
        while c.waits:                                                              # (30 Dec 2026: let go before the things are cut
            pump(app, 0.05)                                                         #  out: the page follows by itself)

    def click(x, y, mods=Qt.NoModifier):
        QTest.mouseClick(c, Qt.LeftButton, mods, _at(ed, x, y))
        pump(app, 0.02)
    drag((580, 605), (230, 350), Qt.ShiftModifier)                                  # Shift + drag: a box
    kinds = sorted(type(i).__name__ for i in ed.multi)
    assert kinds == ["ScanPicture"] * 2 + ["TextBlock"] * 2, kinds                 # (the stamp, the line, two texts. 31 Dec 2026: "12 |
    #                                                        Room 4" is one line as it is printed – it was two cells and a stroke)
    ed._select(None, apply=False)
    click(400, 440)
    drag((400, 440), (380, 560), Qt.ShiftModifier)                                  # (from the stamp itself: a box, no move)
    assert np.array_equal(_pix(ed.session.doc), first)
    ed._select(None, apply=False)
    drag((580, 605), (230, 350), Qt.ShiftModifier)
    click(30, 790, Qt.ShiftModifier)                                               # (empty paper never joins)
    assert len(ed.multi) == 4
    assert ed.m_group.isEnabled() and not ed.m_ungroup.isEnabled()
    QTest.keyClick(c, Qt.Key_G, Qt.ControlModifier)
    assert ed._is_group() and ed.m_ungroup.isEnabled() and not ed.m_group.isEnabled()
    ed._select(None, apply=False)
    click(400, 556)
    assert len(ed.multi) == 4                                                       # one click: all of them
    saved = []
    real = se._store_picture
    monkeypatch.setattr(se, "_store_picture", lambda *a, **k: saved.append(1) or real(*a, **k))
    drag((400, 556), (376, 540))                                                    # a short way: each lands where another lay
    assert len(saved) == 1 and len(ed.multi) == 4 and ed._is_group(), (len(saved), ed.multi)
    now = _pix(ed.session.doc)
    was = first[1050:1185, 540:1040]
    best = min(np.abs(now[1050 + v:1185 + v, 540 + h:1040 + h] - was).mean() for h in range(-52, -43) for v in range(-36, -27))
    assert best < 3.0, best                                                         # the same letters, the "|" and the line with them
    assert _is_paper(now[1160:1200, 560:1100], 14).mean() > 0.99                    # and nothing left where they were
    ed._undo()
    pump(app, 0.1)
    assert np.abs(_pix(ed.session.doc) - first).max() < 3
    click(400, 556)
    assert len(ed.multi) == 4 and ed._is_group()                                    # after Undo it is still one group
    QTest.keyClick(c, Qt.Key_D, Qt.ControlModifier)
    pump(app, 0.1)
    assert len(ed.multi) == 4 and ed._is_group() and not any(po.is_part(i) for i in ed.multi)   # the copy is a group of its own
    ed._undo()
    pump(app, 0.1)
    click(400, 556)
    at = _at(ed, 400, 556)
    QTest.mouseDClick(c, Qt.LeftButton, Qt.NoModifier, at)                          # a double-click: just that text, to type in
    pump(app, 0.1)
    assert not ed.multi and isinstance(ed.sel, pe.TextBlock) and ed.inline.isVisible()
    ed._select(None, apply=False)
    click(400, 556)
    QTest.keyClick(c, Qt.Key_G, Qt.ControlModifier | Qt.ShiftModifier)
    assert not ed._in_group() and len(ed.multi) == 4
    ed.view.canvas._let_go = None
    click(400, 556)
    assert not ed.multi and isinstance(ed.sel, pe.TextBlock)                        # a click picks one of them again


@needs_ben
def test_a_line_right_under_a_stamp_is_not_lost():
    """"সম্মানীয় দাদা" under the owner's stamp: with the rim of the stamp, a rule and slices of the next line in its strip the
    reader gave nothing, and the line was dropped without a word."""
    from udp import text_areas as ta
    g = np.full((300, 900), 244, np.uint8)
    img = Image.fromarray(g)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 82, 900, 86), fill=150)
    d.ellipse((300, -60, 560, 98), fill=70)
    d.rectangle((200, 150, 640, 190), fill=10)                                      # (the line itself, a plain bar here)
    for x in range(20, 880, 60):
        d.rectangle((x, 232, x + 30, 299), fill=10)                                # (the tops of the next line)
    box = (180, 105, 660, 225)
    strip, dx, dy = ta.alone(np.asarray(img), box)
    ink = strip < 200
    ys, xs = np.nonzero(ink)
    assert ys.min() >= 148 + dy and ys.max() <= 192 + dy and ink.sum() > 0.95 * 440 * 40


# ------------------------------------------------------------------ what the reader mixes up
@needs_ben
def test_a_bengali_word_torn_apart_is_put_together_again():
    ch = sl.choice_of("b")

    def words(texts, true):
        x, out = 100.0, []
        for t, r in zip(texts, true):
            box = sl.ink_of(r, ch, shaped=True)
            w = (box[2] - box[0]) * 30
            out.append({"t": t, "x": [x, x + w]})
            x += w + 8
        return out
    right = ["তুই", "আমাকে", "তোর", "বাড়ি", "আমার", "আদরের", "যখন"]
    ws = words(["তুই", "আমা", "তোর", "বাড়ি", "আমার", "আদরের", "যখন"], right)
    ws.insert(3, {"t": "কে", "x": list(ws[2]["x"])})                               # (its end given to the next word)
    ln = {"words": ws}
    assert sl.untangle(ln) and [w["t"] for w in ln["words"]] == right
    right = ["বলে", "আমি", "চরম", "দুঃখিত", "তাই", "হৃদয়ে", "পাষাণ"]
    ln = {"words": words(["বলে", "আমিচ", "রম", "দুঃখিত", "তাই", "হৃদয়ে", "পাষাণ"], right)}     # (a letter over the gap)
    assert sl.untangle(ln) and [w["t"] for w in ln["words"]] == right
    ln = {"words": words(right, right)}
    assert not sl.untangle(ln)


# ------------------------------------------------------------------ found by the owner's PC, 26 Dec 2026
def _seal_page(path, monkeypatch, basic, middle=""):
    """The page with its seal, its letters set the plain way (Pillow on Windows, `basic`) or with the finer spacing (Linux)."""
    way = ImageFont.Layout.BASIC if basic else ImageFont.Layout.RAQM

    def font(size, bold=False):
        return ImageFont.truetype(os.path.join(FONTS, "Inter-SemiBold.ttf" if bold else "Inter-Regular.ttf"), size, layout_engine=way)
    monkeypatch.setitem(globals(), "_font", font)
    img = Image.new("RGB", (1200, 1700), PAPER)
    d = ImageDraw.Draw(img)
    for i, t in enumerate(BODY):
        d.text((130, 640 + 56 * i), t, font=font(32), fill=(24, 24, 26))
    _seal(img, 600, 300, 230, "MUNICIPAL OFFICE")
    if middle:
        d.text((600, 320), middle, font=font(34, True), fill=NAVY, anchor="mm")
    return _pdf(path, img)


@needs_eng
@pytest.mark.parametrize("basic", [True, False])
@pytest.mark.parametrize("middle", ["", "KOLKATA"])
def test_a_round_seal_is_no_straight_line_of_junk(tmp_path, monkeypatch, basic, middle):
    """The box over the upper half of a seal was read as if it were a line ("a fe) ( Y oC"), and that junk threw the text on the
    curve out. A straight word in the middle of the seal is a line and stays."""
    res = se.recognise(_seal_page(tmp_path / "s.pdf", monkeypatch, basic, middle), 0, languages=["eng"])
    assert [" ".join(w["t"] for w in ln["words"]) for ln in res["lines"]] == ([middle] if middle else []) + BODY
    assert "MUNICIPAL OFFICE" in [" ".join(w["t"] for w in ln["words"]) for ln in res["curved"]]


@needs_eng
@pytest.mark.parametrize("wide, want", [(0.97, 16.0), (1.04, 16.0), (0.82, 16 * 0.82 ** 0.5)])
def test_a_size_that_is_picked_is_that_size(letter, wide, want):
    """The width of a line's letters is measured to a pixel: 0.970 is the font's own width, and size 16 is 16 (it came out as
    15.76). A narrow print stays narrow."""
    d = fitz.open(letter[0])
    lines = se.load(d, 0)
    ln = next(x for x in lines if x["words"][0]["t"].startswith("winter"))
    ln["look"]["l"][:3] = ["Arial", float(ln["size"]), wide]
    se.save_lines(d, 0, lines)
    b = next(x for x in pe.text_blocks(d, 0) if x.text.startswith("winter"))
    assert abs(b.size - 16) > 0.05
    pe.replace_text(d, b, "winter now", size=16)
    got = [sp["size"] for bl in d[0].get_text("dict")["blocks"] for x in bl.get("lines", []) for sp in x["spans"]
           if sp["text"].strip().startswith("winter")]
    assert got and abs(got[-1] - want) < 0.1, got
