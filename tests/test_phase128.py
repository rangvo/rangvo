"""Phase 128 – the PDF editor without the freezes (the owner's freezes.log of 21 Dec 2026: 2.6–3.2 s for every click in a
PDF, 20 of 20 entries in PDF Tools). Nothing here measures time – a slow PC must not fail it; it checks that the slow
work isn't done: no picture is unpacked to read text, and a page is read once until it changes."""
import io
import os

import numpy as np
import pymupdf as fitz
from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import pdf_tools as pt
from udp import scan_edit as se

from .test_phase34 import app, pump  # noqa: F401
from .test_phase80 import page  # noqa: F401


def _png(w=400, h=300, seed=1, alpha=False):
    a = np.random.RandomState(seed).randint(0, 255, (h, w, 4 if alpha else 3), np.uint8)
    b = io.BytesIO()
    Image.fromarray(a).save(b, "PNG")
    return b.getvalue()


def _mixed(path, pages=1):
    d = fitz.open()
    for i in range(pages):
        p = d.new_page()
        p.insert_image(fitz.Rect(300, 60, 560, 260), stream=_png(seed=i))
        p.insert_text((60, 100), f"Invoice number {i + 1}", fontsize=14)
        p.insert_text((60, 160), "Total amount 4500", fontsize=11)
        p.draw_line((60, 180), (250, 180))
    d.save(str(path))
    return str(path)


def _watch(monkeypatch):
    """Every get_text that would unpack the page's pictures, and how often a page is read."""
    seen = {"pictures": [], "texts": 0, "objects": 0}
    real = fitz.Page.get_text

    def get_text(self, option="text", *a, **k):
        if option in ("dict", "rawdict", "json", "rawjson"):
            flags = k.get("flags")
            if flags is None or flags & fitz.TEXT_PRESERVE_IMAGES:
                seen["pictures"].append(option)
        return real(self, option, *a, **k)
    monkeypatch.setattr(fitz.Page, "get_text", get_text)
    t, o = pe._find_text_blocks, po._find_objects

    def texts(*a):
        seen["texts"] += 1
        return t(*a)

    def objects(*a):
        seen["objects"] += 1
        return o(*a)
    monkeypatch.setattr(pe, "_find_text_blocks", texts)
    monkeypatch.setattr(po, "_find_objects", objects)
    return seen


def test_moving_and_clicking_reads_the_page_once_and_no_picture(app, page, tmp_path, monkeypatch):  # noqa: F811
    seen = _watch(monkeypatch)
    ed = page.show_tool("edit")
    ed.open_path(_mixed(tmp_path / "a.pdf"))
    pump(app, 0.2)
    c = ed.view.canvas
    b = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("Total"))
    q = c.disp(fitz.Rect(b.rect)).center().toPoint()
    for k in range(12):
        QTest.mouseMove(c, q + QPoint(k * 3, k))
        pump(app, 0.05)
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, q)
    pump(app, 0.1)
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.text == "Total amount 4500"
    page.status_text()
    assert seen["pictures"] == [] and seen["texts"] == 1 and seen["objects"] == 1, seen
    ed.t_text.setPlainText("Total amount 9900")                  # a change: read again – once
    assert ed._apply_text()
    pump(app, 0.2)
    assert any(x.text == "Total amount 9900" for x in pe.text_blocks(ed.session.doc, 0))
    assert seen["pictures"] == [] and seen["texts"] == 2, seen
    ed._undo()
    assert any(x.text == "Total amount 4500" for x in pe.text_blocks(ed.session.doc, 0))
    ed.session.dirty = False


def test_what_is_kept_is_never_old(tmp_path):
    doc = fitz.open(_mixed(tmp_path / "a.pdf", 2))
    n_text, n_obj = len(pe.text_blocks(doc, 0)), len(po.objects(doc, 0))
    got = pe.text_blocks(doc, 0)
    got.clear()                                                  # (the caller's list is its own)
    assert len(pe.text_blocks(doc, 0)) == n_text
    doc[0].insert_text((60, 400), "A new line", fontsize=11)                          # text
    assert len(pe.text_blocks(doc, 0)) == n_text + 1
    doc[0].insert_image(fitz.Rect(60, 500, 160, 600), stream=_png(seed=9))            # a picture
    assert len(po.objects(doc, 0)) == n_obj + 1
    note = doc[0].add_text_annot((400, 500), "look here")                             # a comment
    assert len(po.objects(doc, 0)) == n_obj + 2
    note.set_rect(fitz.Rect(100, 620, 120, 640))
    a = next(o for o in po.objects(doc, 0) if isinstance(o, po.AnnotItem))
    assert abs(a.rect[0] - 100) < 2
    line = next(o for o in po.objects(doc, 0) if getattr(o, "kind", "") == "line")    # a line taken away: also its
    assert any(abs(y - 180) < 1 for _a, y, _b in pe._rules(doc, 0)[0])                 #  use as a border
    po.remove_shape(doc, line)
    assert not any(getattr(o, "kind", "") == "line" for o in po.objects(doc, 0))
    assert not any(abs(y - 180) < 1 for _a, y, _b in pe._rules(doc, 0)[0])
    before = [b.text for b in pe.text_blocks(doc, 1)]
    doc.delete_page(0)                                                                # pages move up
    assert [b.text for b in pe.text_blocks(doc, 0)] == before


def test_only_the_last_pages_are_kept(tmp_path):
    doc = fitz.open()
    for i in range(pe.MEMO_PAGES + 10):
        doc.new_page().insert_text((60, 100), f"Page {i}")
    for i in range(doc.page_count):
        pe.text_blocks(doc, i)
    assert len(doc._udp_memo) <= pe.MEMO_PAGES


def test_a_scan_is_still_a_scan_and_searchable_ones_too():
    doc = fitz.open()
    p = doc.new_page()
    p.insert_image(p.rect, stream=_png(600, 800))
    assert se.is_scanned_page(doc, 0) and po.scan_base(doc, 0) is not None
    p.insert_text((60, 100), "words nobody sees, the hidden layer of a scan", render_mode=3)
    assert se.is_scanned_page(doc, 0)


def test_the_quick_copy_is_the_same_file(tmp_path):
    doc = fitz.open(_mixed(tmp_path / "a.pdf", 3))
    quick = fitz.open("pdf", pe.file_bytes(doc))
    assert [p.get_text() for p in quick] == [p.get_text() for p in doc]
    assert quick[1].get_pixmap().samples == doc[1].get_pixmap().samples
    locked = str(tmp_path / "locked.pdf")
    doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    s = pe.EditSession(locked, "o")
    copy = fitz.open("pdf", s._snapshot())                       # a protected PDF's undo copy stays protected
    assert copy.needs_pass and copy.authenticate("o") and s.doc[0].get_text()


def test_save_keeps_one_copy_of_the_same_picture_in_a_big_pdf(tmp_path, monkeypatch):
    big = fitz.open()
    pic = _png(200, 200, 5, alpha=True)                          # (with a soft mask: two pictures in the file)
    for i in range(30):
        one = fitz.open()
        p = one.new_page()
        p.insert_image(fitz.Rect(50, 50, 250, 250), stream=pic)
        p.insert_image(fitz.Rect(300, 50, 400, 150), stream=_png(60, 60, 100 + i))
        p.insert_text((50, 400), f"see object 12 0 R ({i})")
        big.insert_pdf(one)
    src = str(tmp_path / "big.pdf")
    big.save(src, deflate=True)
    seen = []
    real = fitz.Document.save
    monkeypatch.setattr(fitz.Document, "save", lambda self, *a, **k: (seen.append(k.get("garbage")),
                                                                        real(self, *a, **k))[1])
    monkeypatch.setattr(pt, "MANY_OBJECTS", 50)
    s = pe.EditSession(src)
    out = str(tmp_path / "out.pdf")
    s.save_as(out)
    assert seen[-1] == 2                                         # (never MuPDF's search over every pair)
    assert os.path.getsize(out) < os.path.getsize(src) / 4
    a, b = fitz.open(src), fitz.open(out)
    assert a.page_count == b.page_count == 30
    for i in range(30):
        assert a[i].get_text() == b[i].get_text()
        assert a[i].get_pixmap(dpi=50).samples == b[i].get_pixmap(dpi=50).samples
    big_ones = {i[0] for p in b for i in p.get_images() if i[2] == 200}
    assert len(big_ones) == 1


def test_a_raised_letter_still_belongs_to_its_line():
    doc = fitz.open()
    p = doc.new_page()
    for r in range(40):                                          # (a full page: found by height, not by every pair)
        p.insert_text((60, 60 + r * 18), f"On the {r + 1}", fontsize=12)
        w = fitz.get_text_length(f"On the {r + 1}", fontsize=12)
        p.insert_text((60 + w, 55 + r * 18), "th", fontsize=7)
        p.insert_text((63 + w + 7, 60 + r * 18), "day", fontsize=12)
    text = "\n".join(b.text for b in pe.text_blocks(doc, 0))
    assert not any(b.text.strip() == "th" for b in pe.text_blocks(doc, 0))
    assert text.count("th") >= 40


def _double(c, q):
    for kind, held in ((QEvent.MouseButtonDblClick, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton)):
        QApplication.sendEvent(c, QMouseEvent(kind, QPointF(q), QPointF(c.mapToGlobal(q)), Qt.LeftButton, held,
                                              Qt.NoModifier))


def test_a_double_click_that_reaches_the_page_types(app, page, tmp_path):  # noqa: F811
    ed = page.show_tool("edit")
    ed.open_path(_mixed(tmp_path / "a.pdf"))
    pump(app, 0.2)
    c = ed.view.canvas
    b = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("Total"))
    q = c.disp(fitz.Rect(b.rect)).center().toPoint()
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, q)
    assert ed.inline.isVisible() and ed.inline.box_mode              # one click: selected
    _double(c, q)                                                     # (sent to the page, not to the typing box)
    assert not ed.inline.box_mode and c._drag is None                # … types, and drags nothing
    ed._select(None, apply=False)
    _double(c, c.disp(fitz.Rect(300, 600, 310, 610)).center().toPoint())     # on empty paper: nothing to type in
    assert ed.sel is None and not ed.inline.isVisible()
    ed.session.dirty = False


def test_words_of_a_scan_keep_their_spaces(monkeypatch):
    """Bengali words come from the reader as runs of their own without space characters."""
    from udp import ocr
    asked = []
    real = ocr._run_words
    monkeypatch.setattr(ocr, "_run_words", lambda *a: (asked.append(1), real(*a))[1])
    d = fitz.open()
    d.new_page(width=300, height=100).insert_text((20, 50), "one two", fontsize=20)
    monkeypatch.setattr(fitz.Pixmap, "pdfocr_tobytes", lambda self, **k: d.tobytes())
    words = se._ocr_words(np.zeros((100, 300, 3), np.uint8), "ben", "")
    assert asked and [w[4] for w in words] == ["one", "two"] and words[0][5:] == words[1][5:]
    assert words[0][0] < words[0][2] < words[1][0]


def test_the_big_parts_are_read_ahead_and_the_pages_wait_for_them(app, tmp_path):  # noqa: F811
    from udp.gui import idle_work
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "big.dll").write_bytes(b"x" * 3_000_000)
    (tmp_path / "lib" / "notes.txt").write_bytes(b"y" * 10)
    w = idle_work.WarmFiles([tmp_path / "lib", tmp_path / "gone"], [None, tmp_path / "missing.dll"])
    made = []
    b = idle_work.IdleBuilder([("a", lambda: made.append(1))], warm=w)
    w.join(10)
    assert w.bytes == 3_000_000 and not w.busy()                     # (only the program parts; a missing one is no error)
    b.last_input = 0
    b._step()
    assert made == [1]
    w2 = idle_work.WarmFiles([])
    w2.is_alive = lambda: True                                       # still reading: the page isn't made yet …
    b.steps, b.warm = [("b", lambda: made.append(2))], w2
    b._step()
    assert made == [1]
    w2.started_at -= idle_work.WARM_WAIT_S + 1                       # … but never for good
    b._step()
    assert made == [1, 2]
    w2.start = lambda: None
    b.stop()
    assert w2.halt.is_set()
    parts = idle_work.warm_parts()
    assert any("__pycache__" in str(r) for r in parts.roots)
