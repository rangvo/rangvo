"""Phase 69: Edit text & pictures fast on scans again; "Bring it back here" / "Show it" work.

Edit was slow on scanned pages because PyMuPDF's `get_image_info(xrefs=True)` decodes every picture to find its
object number (0.25 s for one 600-dpi page) and Phase 68 asked it about 30 times a click; changing a word saved the
whole scan as JPEG up to five times. These tests count the expensive calls instead of timing them, so a slower PC
can't make them fail."""
import io
import os
import time

import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import scan_edit

from .test_phase34 import _open, app, pump  # noqa: F401  (app: the shared Qt fixture)
from .test_phase68 import digital, scan


def _count_slow(monkeypatch):
    calls = []
    real = fitz.Page.get_image_info

    def spy(self, *a, **k):
        if k.get("xrefs") or k.get("hashes"):
            calls.append(1)
        return real(self, *a, **k)
    monkeypatch.setattr(fitz.Page, "get_image_info", spy)
    return calls


def _scan_600(path):
    src = fitz.open()
    pg = src.new_page(width=596, height=842)
    pg.draw_rect(pg.rect, color=None, fill=(0.95, 0.95, 0.93))
    for i in range(12):
        pg.insert_text((60, 80 + i * 24), f"Fee of Rs {100 + i} is payable by every candidate today", fontsize=12,
                       color=(0.2, 0.2, 0.2))
    data = pg.get_pixmap(dpi=600).tobytes("jpg", jpg_quality=82)
    d = fitz.open()
    d.new_page(width=596, height=842).insert_image(fitz.Rect(0, 0, 596, 842), stream=data)
    d.save(str(path))
    return str(path)


def test_picture_list_matches_pymupdf_without_its_cost(tmp_path, monkeypatch):
    docs = [fitz.open(digital(tmp_path / "d.pdf")), fitz.open(scan(tmp_path / "s.pdf")),
            fitz.open(scan(tmp_path / "r.pdf", rotate=90))]
    # a picture inside a form (only PyMuPDF can name it – the slow way is used then, once)
    inner = fitz.open()
    inner.new_page(width=200, height=200).insert_image(fitz.Rect(10, 10, 110, 110),
                                                       stream=__import__("tests.test_phase68", fromlist=["x"])._png(
                                                           20, 20, (9, 9, 9)))
    outer = fitz.open()
    outer.new_page().show_pdf_page(fitz.Rect(50, 50, 250, 250), inner, 0)
    docs.append(outer)
    for d in docs:
        want = [(i.get("xref"), tuple(round(v, 1) for v in i["bbox"])) for i in d[0].get_image_info(xrefs=True)]
        got = [(i.get("xref"), tuple(round(v, 1) for v in i["bbox"])) for i in pe.image_infos(d, 0)]
        assert got == want
    calls = _count_slow(monkeypatch)
    for d in docs[:3]:
        for _i in range(5):
            pe.images(d, 0)
            po.objects(d, 0)
            pe.hit(d, 0, 300, 300)
    assert calls == []                                                # never the decoding way on normal pages
    pe.image_infos(docs[3], 0)
    assert calls == []                                                # (the form page: cached from above)


def test_the_cache_follows_every_change(tmp_path):
    d = fitz.open(scan(tmp_path / "s.pdf"))
    [photo] = po.scan_pictures(d, 0)
    before = pe.page_key(d[0])
    po.remove(d, photo)                                               # pixels changed in place, commands not
    assert pe.page_key(d[0]) != before and po.scan_pictures(d, 0) == []
    d2 = fitz.open(digital(tmp_path / "d.pdf"))
    n = len(pe.images(d2, 0))
    d2[0].insert_image(fitz.Rect(10, 10, 40, 40), stream=__import__("tests.test_phase68", fromlist=["x"])._png(
        5, 5, (1, 2, 3)))
    assert len(pe.images(d2, 0)) == n + 1


def test_a_click_on_a_600_dpi_scan_decodes_nothing(app, settings, tmp_path, monkeypatch):  # noqa: F811
    page, ed = _open(app, settings, _scan_600(tmp_path / "big.pdf"))
    calls = _count_slow(monkeypatch)
    decodes = []
    real_pix = fitz.Pixmap

    class Spy(real_pix):
        def __init__(self, *a, **k):
            if len(a) == 2 and isinstance(a[0], fitz.Document):
                decodes.append(a[1])
            super().__init__(*a, **k)
    monkeypatch.setattr(fitz, "Pixmap", Spy)
    t = time.time()
    for x, y in ((200, 200), (300, 500), (200, 200), (500, 800)):
        ed._clicked(x, y)
        ed._marquee_ok(x, y)
        app.processEvents()
    assert calls == [] and decodes == []
    assert time.time() - t < 3.0                                       # (was about 12 s here)
    page.close()


def test_changing_words_on_a_600_dpi_scan_saves_it_once(tmp_path, monkeypatch):
    from tests.test_phase28 import needs_tess, read  # noqa: F401
    if not any(os.path.exists(os.path.join(dd, "eng.traineddata")) for dd in
               ["/usr/share/tesseract-ocr/5/tessdata", "/usr/share/tesseract-ocr/4.00/tessdata",
                r"C:\Program Files\Tesseract-OCR\tessdata", os.environ.get("TESSDATA_PREFIX", "-")]):
        pytest.skip("no English language file for OCR")
    d = fitz.open(_scan_600(tmp_path / "big.pdf"))
    read(d, 0, tmp=tmp_path)
    import cv2
    encodes, decodes = [], []
    real_enc = cv2.imencode
    monkeypatch.setattr(cv2, "imencode", lambda *a, **k: encodes.append(1) or real_enc(*a, **k))
    real_pix = fitz.Pixmap

    class Spy(real_pix):
        def __init__(self, *a, **k):
            if len(a) == 2 and isinstance(a[0], fitz.Document):
                decodes.append(a[1])
            super().__init__(*a, **k)
    monkeypatch.setattr(fitz, "Pixmap", Spy)
    for old, new in (("102", "902"), ("105", "905")):
        b = next(b for b in pe.text_blocks(d, 0) if old in b.text)
        pe.replace_text(d, b, b.text.replace(old, new))
    assert len(encodes) == 2                                          # one JPEG save per change
    assert len(decodes) <= 1                                          # decoded once, then kept in memory
    texts = [b.text for b in pe.text_blocks(d, 0)]
    assert any("902" in t for t in texts) and any("905" in t for t in texts)
    # the old digits are gone from the scan's own pixels (filled with paper at 300-dpi detail)
    xref = pe.images(d, 0)[0].xref
    pix = real_pix(d, xref)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)
    k = pix.width / 596
    first = next(b for b in pe.text_blocks(d, 0) if "902" in b.text)
    x0 = int((first.rect[0] + 55) * k)                                # (about where "102" was written)
    strip = a[int(first.rect[1] * k):int(first.rect[3] * k), x0:x0 + int(30 * k)]
    assert strip.size and strip.min() < 128                           # (new digits there, not a blank hole)


def test_jpeg_quality_is_read_from_the_picture():
    for q in (62, 75, 85, 92):
        b = io.BytesIO()
        Image.new("RGB", (64, 64), (200, 100, 50)).save(b, "JPEG", quality=q)
        d = fitz.open()
        x = d.new_page().insert_image(fitz.Rect(0, 0, 64, 64), stream=b.getvalue())
        assert abs(scan_edit._jpeg_quality(d, x) - q) <= 2


def test_bring_it_back_here_and_show_it(app, tmp_path):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    from udp import config
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    s = config.load()
    db = Database(str(tmp_path / "x.db"))
    win = MainWindow(DownloadManager(s, db), ConverterQueue(s, db), Bridge())
    win.show()
    pump(app, 0.3)
    lm = win.layouts
    for key in ("pdf", "downloads"):
        win.show_page(key)
        lm.detach(key, "window")
        pump(app, 0.2)
        ph = lm.placeholders[key]
        buttons = {b.text(): b for b in ph.findChildren(QPushButton)}
        lm.windows[key].hide()
        QTest.mouseClick(buttons["Show it"], Qt.LeftButton)
        pump(app, 0.2)
        assert lm.windows[key].isVisible() and lm.is_detached(key)
        QTest.mouseClick(buttons["Bring it back here"], Qt.LeftButton)
        pump(app, 0.2)
        assert not lm.is_detached(key) and win.stack.currentWidget() is win.pages[key]
        assert not lm.windows[key].isVisible()
    win._quitting = True
    for w in lm.windows.values():
        w.hide()
    win.hide()
    db.close()
