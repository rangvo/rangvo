"""Phase 143 (the register part): a picture on a PDF page becomes editable – in its own look, or as a clean table; the
right-click menu shows what fits the picture; Excel and Word. All names and numbers here are made up."""
import io
import os
import time

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")
pytest.importorskip("rapidocr")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from udp import page_objects as po  # noqa: E402
from udp import page_table as tb  # noqa: E402
from udp import pdf_edit as pe  # noqa: E402
from udp import pic_clean, pic_table, scan_edit  # noqa: E402

from .test_phase34 import _open, app, pump, wait  # noqa: E402,F401

ROWS = [("Date", "Item", "Qty", "Rate", "Amount"), ("02/12/2026", "Rice", "12", "45.50", "546"),
        ("05/12/2026", "Mustard oil", "7", "140", "980"), ("06/12/2026", "Sugar", "15", "44", "660"),
        ("09/12/2026", "Tea", "3", "310.25", "930.75"), ("", "Total", "", "", "3116.75")]


def _face(size, bold=False):
    ch = pe.match_font("Arial", bold=bold, family="Arial")
    return ImageFont.truetype(ch.path, size) if ch.path else ImageFont.load_default(size)


def sheet(rows=ROWS, scale=1, lines=True, xs=(4, 104, 224, 284, 364, 464), pitch=24):
    """A screenshot of a spreadsheet."""
    k = scale
    im = Image.new("RGB", ((xs[-1] + 5) * k, (len(rows) * pitch + 9) * k), "white")
    d = ImageDraw.Draw(im)
    if lines:
        d.rectangle([xs[0] * k, 4 * k, xs[-1] * k, (4 + pitch) * k], fill="#c6e0b4")
        for x in xs:
            d.line([(x * k, 4 * k), (x * k, (4 + pitch * len(rows)) * k)], fill="black", width=k)
        for r in range(len(rows) + 1):
            d.line([(xs[0] * k, (4 + pitch * r) * k), (xs[-1] * k, (4 + pitch * r) * k)], fill="black", width=k)
    for r, row in enumerate(rows):
        f = _face(14 * k, r in (0, len(rows) - 1))
        for c, t in enumerate(row):
            right = c >= 2 and r
            x = (xs[c + 1] - 5) * k if right else (xs[c] + 5) * k
            d.text((x, (4 + pitch * r + pitch / 2) * k), t, font=f, fill="black", anchor="rm" if right else "lm")
    return im


def png(im) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def photo_of(im, seed=1):
    """The sheet photographed: leaning, unevenly lit, noisy, on a brown table."""
    rnd = np.random.default_rng(seed)
    a = np.asarray(im.convert("RGB")).astype("float32")
    h, w = a.shape[:2]
    a = a * 0.9 + rnd.normal(0, 5, (h, w, 1))
    a *= np.linspace(1.0, 0.78, w)[None, :, None]
    W, H = w + 260, h + 260
    m = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]),
                                    np.float32([[118, 150], [w + 128, 112], [w + 146, h + 120], [136, h + 150]]))
    back = np.zeros((H, W, 3), "float32") + np.float32([98, 68, 46]) + rnd.normal(0, 5, (H, 1, 1))
    on = cv2.warpPerspective(np.ones((h, w), "float32"), m, (W, H))[..., None]
    out = cv2.warpPerspective(np.clip(a, 1, 255), m, (W, H)) * on + back * (1 - on)
    return Image.fromarray(np.clip(out, 0, 255).astype("uint8"))


def cells(t):
    return [[c.get("t", "") for c in r["cells"]] for r in t["rows"]]


def pdf_with(tmp_path, *pics, name="a.pdf", rot=0, full=False):
    d = fitz.open()
    p = d.new_page()
    if full:
        p.insert_image(p.rect, stream=pics[0])
    else:
        p.insert_text((60, 60), "The normal text of the PDF.")
        y = 90
        for raw in pics:
            w, h = Image.open(io.BytesIO(raw)).size
            k = min(470 / w, 0.75 if w < 700 else 1)
            p.insert_image((60, y, 60 + w * k, y + h * k), stream=raw)
            y += h * k + 24
    if rot:
        p.set_rotation(rot)
    d.save(str(tmp_path / name))
    return str(tmp_path / name)


# ================================================================== reading
def test_a_screenshots_table_is_read_cell_by_cell(tmp_path):
    f = tmp_path / "s.png"
    f.write_bytes(png(sheet()))
    t = pic_table.read(str(f))
    assert cells(t) == [list(r) for r in ROWS]
    assert t["rows"][0]["head"] and not t["rows"][1]["head"]
    assert t["rows"][0]["cells"][0]["bg"] == "#c6e0b4" and "bg" not in t["rows"][1]["cells"][0]
    assert t["rows"][2]["cells"][4]["al"] == "right" and t["rows"][2]["cells"][1]["al"] == "left"
    assert sum(1 for r in t["rows"] for c in r["cells"] if c.get("q")) <= 1


def test_a_leaning_photo_of_the_same_sheet_is_read_too(tmp_path):
    f = tmp_path / "p.png"
    photo_of(sheet(scale=3)).save(f)
    t = pic_table.read(str(f))
    want = [list(r) for r in ROWS]
    wrong = [(a, b) for ra, rb in zip(want, cells(t)) for a, b in zip(ra, rb) if a.replace(" ", "") != b.replace(" ", "")]
    got = {id(c): c for r in t["rows"] for c in r["cells"]}
    marked = [c["t"] for c in got.values() if c.get("q")]
    assert len(t["rows"]) == len(ROWS) and len(t["cols"]) == 5
    assert len(wrong) <= 2 and all(b in marked for _a, b in wrong)          # (nothing wrong without its mark)


def test_a_table_without_lines_is_found_by_its_columns(tmp_path):
    f = tmp_path / "w.png"
    f.write_bytes(png(sheet(lines=False)))
    t = pic_table.read(str(f))
    assert cells(t)[2] == ["05/12/2026", "Mustard oil", "7", "140", "980"] and not t["lined"]


def test_what_kind_of_picture():
    assert pic_table.look(png(sheet())) == "table"
    assert pic_table.look(png(sheet(lines=False))) == "table"
    im = Image.new("RGB", (900, 600), "#f4f3ee")
    ImageDraw.Draw(im).multiline_text((60, 50), "Please note that the meeting on Friday\nis moved to Monday at ten in the "
                                      "morning.\nThe room stays the same as before.\nBring the printed list of parts.",
                                      font=_face(30), fill="#222222", spacing=16)
    assert pic_table.look(png(im)) == "text"
    a = np.zeros((400, 500, 3), "uint8")
    a[..., 0] = np.linspace(20, 220, 500)[None, :]
    a[..., 1] = np.linspace(200, 30, 400)[:, None]
    assert pic_table.look(png(Image.fromarray(a))) == "photo"
    im = Image.new("RGB", (700, 260), "#efe9dd")
    d = ImageDraw.Draw(im)
    pts = [(60 + i * 9, 130 + 60 * np.sin(i / 3.0) * np.cos(i / 11.0)) for i in range(62)]
    d.line(pts, fill="#1c2a78", width=6)
    assert pic_table.look(png(im)) == "ink"


def test_no_table_is_said_not_guessed(tmp_path):
    f = tmp_path / "n.png"
    Image.new("RGB", (400, 300), "white").save(f)
    with pytest.raises(pic_table.NoTable):
        pic_table.read(str(f))


def test_a_date_or_serial_number_that_cant_be_right_is_marked_never_changed():
    rows = [{"head": False, "cells": [{"t": t}, {"t": n}]} for t, n in
            (("2-4-14", "101"), ("3.4-14", "102"), ("4-14-41", "103"), ("35-4-14", "704"), ("6-4-14", "105"), ("7-4-14", "106"))]
    pic_table._patterns(rows, True)
    got = [(r["cells"][0]["t"], r["cells"][0].get("q", 0), r["cells"][1]["t"], r["cells"][1].get("q", 0)) for r in rows]
    assert got[1][:2] == ("3-4-14", 0)                          # (a pen's dash read as a dot is no digit)
    assert got[3] == ("35-4-14", 1, "704", 1)
    assert [g[2] for g in got] == ["101", "102", "103", "704", "105", "106"]


# ================================================================== the table on the page
@pytest.fixture(scope="module")
def table(tmp_path_factory):
    f = tmp_path_factory.mktemp("t") / "s.png"
    f.write_bytes(png(sheet()))
    return pic_table.read(str(f))


def test_a_gap_inside_a_date_is_closed_no_digit_changes():
    """His PC, 29 Dec: "02/12/2026" in Windows' Arial was read as "02/1 2/2026"."""
    def one(t, hand=False):
        rows = [{"head": False, "cells": [{"t": t}]}]
        pic_table._patterns(rows, hand)
        return rows[0]["cells"][0]
    assert one("02/1 2/2026") == {"t": "02/12/2026"}
    assert one("2 0-11-2008", True) == {"t": "20-11-2008", "q": 1}          # (a pen's: still to be looked at)
    for t in ("12 50", "98300 12345", "1 250.00", "12 / 45 / 2026 1", "Flat 2 3/4"):
        assert one(t)["t"] == t


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
def test_the_table_is_real_text_and_stays_editable_after_saving(tmp_path, table, rot):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((60, 60), "Before")
    p.set_rotation(rot)
    it = tb.put(d, 0, (60, 90, 535, 640), table)
    m = tb.model(d, it)
    r, c, box = next(q for q in tb.places(m) if q[:2] == (2, 1))
    assert "Mustard" in d[0].get_textbox(box + (-1, -1, 1, 1))
    tb.set_text(m, 2, 1, "Sesame oil")
    it = tb.update(d, it, m)
    assert len(tb.tables(d, 0)) == 1
    out = tmp_path / "o.pdf"
    d.save(str(out), garbage=4, deflate=True)
    e = fitz.open(str(out))
    t = tb.tables(e, 0)[0]
    text = e[0].get_text()
    assert "Sesame oil" in text and "Mustard" not in text and "Before" in text
    assert tb.cell_of(tb.model(e, t), 2, 1)["t"] == "Sesame oil"
    assert not e[0].get_images()                                 # (the photo isn't hidden in the file)
    tb.remove(e, t)
    assert not tb.tables(e, 0) and "Sesame" not in e[0].get_text() and "Before" in e[0].get_text()


def test_dates_and_spaces_are_found_in_the_saved_pdf(tmp_path, table, monkeypatch):
    """The owner's PC, 29 Dec: Windows' Arial has one shape for the hyphen and the soft hyphen, and one for both spaces. The
    table looked right, but "20-11-2008" and "Rina Das" could not be found or copied. A font made the same way:"""
    from fontTools.ttLib import TTFont
    real = tb._font(False)
    t = TTFont(io.BytesIO(real[1].buffer), fontNumber=0)
    for sub in t["cmap"].tables:
        if sub.isUnicode() and 0x20 in sub.cmap:
            sub.cmap[0xA0], sub.cmap[0xAD] = sub.cmap[0x20], sub.cmap[0x2D]
    t.save(str(tmp_path / "like_arial.ttf"))
    like = fitz.Font(fontfile=str(tmp_path / "like_arial.ttf"))
    monkeypatch.setattr(tb, "_font", lambda bold: (real[0], like))
    m = {**table, "rows": [{**r, "cells": [dict(c) for c in r["cells"]]} for r in table["rows"]]}
    m["rows"][2]["cells"][1]["t"] = "Rina Das 20-11-2008"
    d = fitz.open()
    d.new_page()
    tb.put(d, 0, (60, 90, 535, 640), m)
    d.save(str(tmp_path / "o.pdf"), garbage=4, deflate=True)
    text = fitz.open(str(tmp_path / "o.pdf"))[0].get_text()
    assert "\u00ad" not in text and "\u00a0" not in text and "20-11-2008" in text.replace("\n", " "), ascii(text[:300])


def test_the_tables_letters_and_lines_are_no_things_of_their_own(table):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((60, 60), "Before the table")
    tb.put(d, 0, (60, 90, 535, 640), table)
    assert [b.text for b in pe.text_blocks(d, 0)] == ["Before the table"]
    assert [type(o).__name__ for o in po.objects(d, 0)] == ["TableItem"]
    assert isinstance(pe.hit(d, 0, 200, 120), po.TableItem)
    n, bad = pe.find_replace(d, "Mustard", "Sesame")
    assert (n, bad) == (1, []) and "Sesame oil" in d[0].get_text()


def test_rows_move_copy_and_order(table):
    d = fitz.open()
    d.new_page()
    it = tb.put(d, 0, (60, 90, 535, 640), table)
    m = tb.model(d, it)
    tb.add_row(m, 2)
    tb.set_text(m, 2, 1, "Salt")
    it = tb.update(d, it, m)
    assert it.rows == len(ROWS) + 1
    tb.delete_row(m, 2)
    it = tb.update(d, it, m)
    assert it.rows == len(ROWS) and "Salt" not in d[0].get_text()
    to = fitz.Rect(it.rect) + (10, 40, 10, 40)
    it = tb.move(d, it, to)
    assert abs(fitz.Rect(it.rect).y0 - to.y0) < 0.1 and it.rows == len(ROWS)
    clip = po.make_clip(d, [it])
    po.paste_clip(d, 0, clip, 200)
    assert len(tb.tables(d, 0)) == 2
    po.layer(d, tb.tables(d, 0)[0], False)
    assert len(tb.tables(d, 0)) == 2


def test_excel_has_real_numbers_dates_and_a_working_total(tmp_path, table):
    import datetime

    from openpyxl import load_workbook
    m = {**table, "rows": [{**r, "cells": [dict(c) for c in r["cells"]]} for r in table["rows"]]}
    m["rows"][3]["cells"][1]["q"] = 1
    out = tb.to_xlsx(m, str(tmp_path / "t.xlsx"))
    ws = load_workbook(out).active
    assert ws["A2"].value == datetime.datetime(2026, 12, 2) and ws["A2"].number_format == "dd/mm/yyyy"
    assert ws["C2"].value == 12 and ws["D2"].value == 45.5 and ws["D2"].number_format == "0.00"
    assert ws["E6"].value == "=SUM(E2:E5)" and ws["A1"].font.bold and ws.freeze_panes == "A2"
    assert ws["B4"].comment is not None and ws["B4"].fill.fgColor.rgb.endswith("FFD9A0") and ws["B3"].comment is None


def test_a_total_that_doesnt_add_up_stays_as_it_was_read(tmp_path, table):
    from openpyxl import load_workbook
    m = {**table, "rows": [{**r, "cells": [dict(c) for c in r["cells"]]} for r in table["rows"]]}
    m["rows"][1]["cells"][4]["t"] = "545"
    ws = load_workbook(tb.to_xlsx(m, str(tmp_path / "t.xlsx"))).active
    assert ws["E6"].value == 3116.75


def test_a_text_like_a_formula_stays_text(tmp_path, table):
    from openpyxl import load_workbook
    m = {**table, "rows": [{**r, "cells": [dict(c) for c in r["cells"]]} for r in table["rows"]]}
    m["rows"][1]["cells"][1]["t"] = "=HYPERLINK(1)"
    m["rows"][2]["cells"][1]["t"] = "007"
    ws = load_workbook(tb.to_xlsx(m, str(tmp_path / "t.xlsx"))).active
    assert ws["B2"].data_type == "s" and ws["B3"].value == "007"


def test_word_has_a_real_table(tmp_path, table):
    docx = pytest.importorskip("docx")
    d = docx.Document(tb.to_docx(table, str(tmp_path / "t.docx")))
    assert [c.text for c in d.tables[0].rows[2].cells] == list(ROWS[2])


# ================================================================== typing in the picture itself
def test_a_number_in_a_screenshot_is_changed_in_its_own_look(tmp_path):
    raw = png(sheet())
    path = pdf_with(tmp_path, raw)
    d = fitz.open(path)
    r = fitz.Rect(pe.images(d, 0)[0].rect)
    copy = tmp_path / "copy.pdf"
    d.save(str(copy))
    got = pic_table.read_in_place(str(copy), 0, tuple(r), ["eng"])
    scan_edit.add_lines(d, 0, got)
    words = [b.text for b in pe.text_blocks(d, 0) if b.scan]
    assert "Item" in words and "Qty" in words and "660" in words           # (no "[tem", no "loty")
    before = d[0].get_pixmap(dpi=150, clip=r)
    b = next(b for b in pe.text_blocks(d, 0) if b.scan and b.text == "12")
    pe.replace_text(d, b, "18000")
    line = next(x for x in scan_edit.load(d, 0) if x["words"] and x["words"][0]["t"] == "18000")
    assert line["cell"][0] <= line["rect"][0] and line["rect"][2] <= line["cell"][1]        # (inside its cell)
    after = d[0].get_pixmap(dpi=150, clip=r)
    a, z = (np.frombuffer(p.samples, "uint8").reshape(p.height, p.width, 3).astype(int) for p in (before, after))
    ys, xs = np.nonzero(np.abs(a - z).max(axis=2) > 24)
    box = (fitz.Rect(b.rect) - (r.x0, r.y0, r.x0, r.y0)) * (150 / 72) + (-90, -12, 12, 12)
    assert len(xs) and xs.min() > box.x0 and xs.max() < box.x1 and ys.min() > box.y0 and ys.max() < box.y1   # only there
    with pytest.raises(ValueError):
        b = next(b for b in pe.text_blocks(d, 0) if b.scan and b.text == "7")
        pe.replace_text(d, b, "a text that is much too long for so small a cell")


# ================================================================== clean up
def test_the_paper_goes_the_ink_stays():
    im = Image.new("RGB", (600, 240), "#d8cfbe")
    ImageDraw.Draw(im).line([(80, 150), (200, 60), (260, 180), (420, 90), (520, 140)], fill="#1c2a78", width=7)
    a = np.asarray(im).astype("float32") * np.linspace(1.1, 0.75, 600)[None, :, None]
    raw = png(Image.fromarray(np.clip(a, 0, 255).astype("uint8")))
    out = Image.open(io.BytesIO(pic_clean.remove_paper(raw)))
    al = np.asarray(out.getchannel("A"))
    assert al[10:40, 10:590].max() < 12 and al[200:235, 10:590].max() < 12            # paper: gone, also in the shade
    assert al[58:64, 197:203].max() > 230
    ink = np.asarray(out.convert("RGB"))[al > 220].mean(axis=0)
    assert ink[2] > ink[0] + 40                                                       # still a blue pen


def test_straighten_and_black_and_white():
    raw = png(photo_of(sheet(scale=3)))
    flat = pic_clean.straighten(raw)
    assert flat is not None
    g = cv2.cvtColor(np.asarray(Image.open(io.BytesIO(flat)).convert("RGB")), cv2.COLOR_RGB2GRAY)
    hor, _ver = pic_table._rules(pic_table._ink(g), g.shape)
    assert hor and max(abs(r.a) for r in hor) < 0.01
    assert pic_clean.straighten(png(sheet(scale=2))) is None
    bw = np.asarray(Image.open(io.BytesIO(pic_clean.black_white(raw, True))).convert("RGB"))
    assert ((bw < 40) | (bw > 215)).mean() > 0.9
    grey = np.asarray(Image.open(io.BytesIO(pic_clean.black_white(raw, False))).convert("RGB")).astype(int)
    assert np.abs(grey[..., 0] - grey[..., 2]).max() == 0


# ================================================================== in the editor
@pytest.fixture
def settings():
    from udp.config import Settings
    return Settings()


def menu_of(ed, x, y):
    got = {}

    def grab(m, _pos):
        def walk(menu, under=""):
            for a in menu.actions():
                if not a.isSeparator():
                    name = a.text().split("\t")[0]
                    got[under + name] = a
                    if a.menu():
                        walk(a.menu(), name + " > ")
        walk(m)
        ed._kept = m
    ed._run_menu = grab
    ed._menu_at(x, y, QPoint(0, 0))
    return got


def click(app, ed, x, y, double=False):
    c = ed.view.canvas
    p = fitz.Point(x, y) * c.to_disp
    (QTest.mouseDClick if double else QTest.mouseClick)(c, Qt.LeftButton, Qt.NoModifier, QPoint(round(p.x), round(p.y)))
    pump(app, 0.1)


def test_the_menu_shows_what_fits_and_stays_short(app, settings, tmp_path):
    a = np.zeros((300, 400, 3), "uint8")
    a[..., 0] = np.linspace(20, 220, 400)[None, :]
    page, ed = _open(app, settings, pdf_with(tmp_path, png(sheet()), png(Image.fromarray(a))))
    t0 = time.monotonic()
    m = menu_of(ed, 200, 130)
    assert time.monotonic() - t0 < 0.6
    assert "Make a clean table" in m and "Edit the text, same look" in m and "Save as > Excel…" in m
    assert {"Crop…", "Duplicate", "Copy", "Delete", "Layer order", "Align on the page", "Turn and flip > Turn 90°",
            "Turn and flip > Flip horizontally", "Turn and flip > Flip vertically"} <= set(m)        # nothing got lost
    assert len([k for k in m if " > " not in k]) <= 12
    m = menu_of(ed, 200, 400)
    assert "Make a clean table" not in m and "Edit the text, same look" not in m and "Black and white" in m
    page.close()


def test_a_picture_becomes_a_table_cells_are_typed_and_undone(app, settings, tmp_path):
    page, ed = _open(app, settings, pdf_with(tmp_path, png(sheet())))
    menu_of(ed, 200, 130)["Make a clean table"].trigger()
    assert ed._table_busy and wait(app, lambda: not ed._table_busy, 90)
    pump(app, 0.2)
    doc = ed.session.doc
    t = tb.tables(doc, 0)[0]
    assert not pe.images(doc, 0) and t.rows == len(ROWS) and "Table made" in ed.result.msg.text()
    ed._drop_cell()
    box = next(q[2] for q in tb.places(tb.model(doc, t)) if q[:2] == (2, 1))
    click(app, ed, (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
    assert ed._cell[1:] == (2, 1) and ed.cell_box.isVisible() and ed.cell_box.text() == "Mustard oil"
    ed.cell_box.selectAll()
    QTest.keyClicks(ed.cell_box, "Sesame oil")
    assert ed._pending()
    QTest.keyClick(ed.cell_box, Qt.Key_Tab)
    assert ed._cell[1:] == (2, 2) and "Sesame oil" in ed.session.doc[0].get_text()
    QTest.keyClick(ed.cell_box, Qt.Key_Down)
    assert ed._cell[1:] == (3, 2)
    ed.cell_box.setText("99")
    QTest.keyClick(ed.cell_box, Qt.Key_Escape)
    assert ed._cell is None and tb.cell_of(tb.model(ed.session.doc, tb.tables(ed.session.doc, 0)[0]), 3, 2)["t"] == "15"
    m = menu_of(ed, box.x0 + 5, box.y0 + 5)
    m["Add a row below"].trigger()
    pump(app, 0.1)
    assert tb.tables(ed.session.doc, 0)[0].rows == len(ROWS) + 1 and ed._cell[1:] == (3, 0)
    ed._drop_cell()
    for _ in range(3):
        ed._undo()
    pump(app, 0.1)
    assert pe.images(ed.session.doc, 0) and not tb.tables(ed.session.doc, 0)              # the picture is back
    page.close()


def test_doubtful_cells_are_orange_on_the_screen_only(app, settings, tmp_path, table):
    m = {**table, "rows": [{**r, "cells": [dict(c) for c in r["cells"]]} for r in table["rows"]]}
    for r, c in ((1, 1), (3, 3)):
        m["rows"][r]["cells"][c]["q"] = 1
    d = fitz.open()
    d.new_page()
    tb.put(d, 0, (60, 90, 535, 640), m)
    d.save(str(tmp_path / "q.pdf"))
    page, ed = _open(app, settings, str(tmp_path / "q.pdf"))
    n = tb.tables(ed.session.doc, 0)[0].doubts
    assert n >= 2 and len(ed.view.canvas.overlays) == n
    px = ed.session.doc[0].get_pixmap()
    a = np.frombuffer(px.samples, "uint8").reshape(-1, 3).astype(int)
    assert not ((a[:, 0] > 230) & (a[:, 2] < 180) & (a[:, 1] > 120) & (a[:, 1] < 215)).any()       # (nothing orange in the PDF)
    ed._next_doubt(tb.tables(ed.session.doc, 0)[0])
    first = ed._cell[1:]
    QTest.keyClick(ed.cell_box, Qt.Key_Return)                          # Enter = right
    assert tb.tables(ed.session.doc, 0)[0].doubts == n - 1 and ed._cell[1:] != first
    said = [ed.obj_list.item(i).text() for i in range(ed.obj_list.count())]
    assert any(f"{n - 1} to check" in x for x in said) or n == 1, said     # (his PC, 29 Dec: the list kept the old number)
    ed._drop_cell()
    page.close()


def test_a_double_click_types_in_the_screenshot(app, settings, tmp_path):
    page, ed = _open(app, settings, pdf_with(tmp_path, png(sheet())))
    r = fitz.Rect(pe.images(ed.session.doc, 0)[0].rect)
    y = r.y0 + r.height * (4 + 24 * 2.5) / 153
    click(app, ed, r.x0 + r.width * 232 / 469, y, double=True)           # (the empty left end of the cell with the 7)
    assert ed._scan_busy and wait(app, lambda: not ed._scan_busy, 90)
    pump(app, 0.3)
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.text == "7" and ed.inline.isVisible()
    page.close()


def test_a_scanned_page_that_is_a_table(app, settings, tmp_path):
    page, ed = _open(app, settings, pdf_with(tmp_path, png(photo_of(sheet(scale=3))), full=True))
    m = menu_of(ed, 300, 420)
    assert "Make a clean table" in m
    m["Make a clean table"].trigger()
    assert wait(app, lambda: not ed._table_busy, 90)
    pump(app, 0.2)
    assert tb.tables(ed.session.doc, 0) and tb.tables(ed.session.doc, 0)[0].rect[0] >= 30
    ed._drop_cell()
    page.close()


def test_the_picture_saved_as_excel_stays_a_picture(app, settings, tmp_path, monkeypatch):
    page, ed = _open(app, settings, pdf_with(tmp_path, png(sheet())))
    out = str(tmp_path / "out.xlsx")
    monkeypatch.setattr(ed, "_ask_name", lambda *_a: out)
    menu_of(ed, 200, 130)["Save as > Excel…"].trigger()
    assert wait(app, lambda: os.path.isfile(out) and "Saved" in ed.result.msg.text(), 90)
    assert pe.images(ed.session.doc, 0) and not ed.session.dirty
    page.close()


def test_a_whole_page_is_searched_again_after_one_line_was_read_alone():
    """Found on the way (handwriting._run): the reader kept the switches of its last call."""
    from udp import handwriting, ppocr
    a = np.asarray(sheet(scale=2))[:, :, ::-1].copy()
    eng = handwriting._get_engine()
    eng(a[10:50, 10:200], use_det=False, use_cls=False, use_rec=True)
    assert ppocr is not None and len(handwriting._run(a)) >= 4



def test_a_hindi_table_is_read_cell_by_cell_and_what_isnt_certain_is_marked(tmp_path):
    import shutil

    from udp import ocr
    for lg in ("hin", "eng"):
        have = os.path.join(ocr.tessdata_dir(), f"{lg}.traineddata")
        here = f"/usr/share/tesseract-ocr/5/tessdata/{lg}.traineddata"
        if not os.path.isfile(have):
            if not os.path.isfile(here):
                pytest.skip("Hindi isn't installed here")
            shutil.copy(here, have)
    rows = [("राम कुमार", "रामपुर", "1250"), ("सीता देवी", "सोनपुर", "980"), ("मोहन लाल", "नया गाँव", "2340")]
    xs = [10, 150, 290, 400]
    d = fitz.open()
    p = d.new_page(width=600, height=700)
    for i in range(4):
        p.draw_line((10, 10 + i * 30), (400, 10 + i * 30))
    for x in xs:
        p.draw_line((x, 10), (x, 100))
    for r, row in enumerate(rows):
        for c, t in enumerate(row):
            pe._write(p, fitz.Rect(xs[c] + 6, 14 + r * 30, xs[c] + 300, 60 + r * 30), t, pe.match_font("Arial", family="Arial"),
                      13, "#000000", False, False, "left", baseline=30 + r * 30, single=True)
    f = tmp_path / "h.png"
    p.get_pixmap(dpi=200, clip=(0, 0, 410, 110)).save(str(f))
    t = pic_table.read(str(f), ["hin", "eng"])
    wrong = [c for want, r in zip(rows, t["rows"]) for w, c in zip(want, r["cells"]) if c["t"] != w]
    assert len(t["rows"]) == 3 and all(c.get("q") for c in wrong)                   # (nothing wrong without its mark)
    e = fitz.open()
    e.new_page()
    it = tb.put(e, 0, (60, 60, 500, 300), t)                                        # (letters that join, in a small table)
    assert it.rows == 3


def test_the_text_over_and_under_a_photographed_table_comes_along(tmp_path):
    im = sheet(scale=3)
    big = Image.new("RGB", (im.width + 40, im.height + 230), "white")
    big.paste(im, (20, 120))
    d = ImageDraw.Draw(big)
    d.text((300, 60), "STOCK REGISTER", font=_face(60, True), fill="black", anchor="lm")
    d.text((24, im.height + 160), "NOTE: Changes must be signed.", font=_face(36, True), fill="black", anchor="lm")
    f = tmp_path / "n.png"
    photo_of(big).save(f)
    t = pic_table.read(str(f))
    assert [ln["t"].replace(" ", "") for ln in t["above"]] == ["STOCKREGISTER"]
    assert [ln["t"].replace(" ", "") for ln in t["below"]] == ["NOTE:Changesmustbesigned."]


def test_a_picture_opened_on_its_own_offers_the_table_wherever_you_click(app, settings, tmp_path):
    """The owner, 29 Dec: "if anyone uploads only the image … the feature will not be available then?" – a click on a line,
    the border or a stamp of the picture picked that thing, and its menu had no table in it."""
    big = Image.new("RGB", (1560, 1500), "white")
    big.paste(sheet(scale=3), (60, 160))
    f = tmp_path / "alone.png"
    photo_of(big).save(f)
    page, ed = _open(app, settings, str(f))
    assert wait(app, lambda: ed.session is not None and ed.table_b.isVisible(), 20)
    assert "*.png" in ed.file.filters.split(";;")[0] and "*.pdf" in ed.file.filters.split(";;")[0]   # (Browse shows it)
    w, h = ed.session.doc[0].rect.width, ed.session.doc[0].rect.height
    seen = set()
    for fx in (0.02, 0.2, 0.35, 0.5, 0.75, 0.98):
        for fy in (0.02, 0.2, 0.3, 0.45, 0.8):
            m = menu_of(ed, w * fx, h * fy)
            seen.add(type(ed.sel).__name__)
            assert "Make a clean table" in m and "Save as > Excel…" in m, (fx, fy, type(ed.sel))
    ed._select(None, apply=False)
    ed.table_b.click()
    assert wait(app, lambda: not ed._table_busy, 90)
    pump(app, 0.3)
    t = tb.tables(ed.session.doc, 0)[0]
    assert tb.model(ed.session.doc, t)["size"] > 11 * w / 700            # (a sheet of several A4s: letters to match)
    ed._drop_cell()
    out = str(tmp_path / "saved.pdf")
    ed.session.save_as(out)
    d = fitz.open(out)
    assert not [x for x in range(1, d.xref_length()) if d.xref_get_key(x, "Subtype")[1] == "/Image"]     # the photo is gone
    assert os.path.getsize(out) < 200_000
    page.close()


def test_a_deleted_picture_isnt_left_hidden_in_the_file(tmp_path):
    a, b = png(sheet()), png(sheet(lines=False))
    s = pe.EditSession(pdf_with(tmp_path, a, b))
    s.checkpoint()
    pics = pe.images(s.doc, 0)
    pe.delete_image(s.doc, pics[0])
    left = pe.images(s.doc, 0)
    assert len(left) == 1 and left[0].height == pics[1].height
    s.save_as(str(tmp_path / "o.pdf"))
    d = fitz.open(str(tmp_path / "o.pdf"))
    assert len([x for x in range(1, d.xref_length()) if d.xref_get_key(x, "Subtype")[1] == "/Image"]) == 1
    s.undo()
    assert len(pe.images(s.doc, 0)) == 2


def test_the_same_picture_twice_only_one_is_deleted(tmp_path):
    d = fitz.open()
    p = d.new_page()
    x = p.insert_image((60, 60, 260, 130), stream=png(sheet()))
    p.insert_image((60, 200, 260, 270), xref=x)
    d.new_page().insert_image((60, 60, 260, 130), xref=x)
    pe.delete_image(d, pe.images(d, 0)[0])
    assert len(pe.images(d, 0)) == 1 and len(pe.images(d, 1)) == 1
    assert d[0].get_pixmap(clip=pe.images(d, 0)[0].rect).color_count() > 3
    pe.delete_image(d, pe.images(d, 0)[0])
    assert not pe.images(d, 0) and len(pe.images(d, 1)) == 1
    assert d[1].get_pixmap(clip=(60, 60, 260, 130)).color_count() > 3
