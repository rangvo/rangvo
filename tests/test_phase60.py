"""Phase 60: Scan & enhance quality at 1200 / 2400 dpi (big scans open, the real resolution is used and kept, no
loss in the PDF), the retouch brush with the paper's own colour / heal / a picked colour, and printing exactly the
pages you want (current · odd · even · a list · reverse · 2 or 4 per sheet); the PDF tools' open windows start in
the last folder used."""
import os

import pytest

from .test_phase34 import _scan_tool, app, wait  # noqa: F401  (app: the shared Qt fixture)


def _pdf(n):
    import pymupdf as fitz
    d = fitz.open()
    for i in range(n):
        d.new_page().insert_text((72, 100), f"Page {i + 1}", fontsize=30)
    return d


# ================================================================== opening big and deep scans
def test_big_and_16_bit_scans_open(tmp_path):
    import cv2
    import numpy as np
    from udp import docscan as ds
    # a 1200-dpi colour A4 is ~139 MP – more than Pillow opens; scans go through OpenCV
    big = np.full((12000, 16000, 3), 200, np.uint8)               # 192 MP
    big[100:200, 100:300] = 10
    p = str(tmp_path / "big.png")
    cv2.imwrite(p, big, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    del big
    img = ds.load(p)
    assert img.shape == (12000, 16000, 3) and img[150, 150, 0] == 10
    del img
    deep = (np.full((40, 60, 3), 50000, np.uint16))
    deep[0, 0] = (65535, 0, 0)
    p16 = str(tmp_path / "deep.png")
    cv2.imwrite(p16, deep)
    got = ds.load(p16)
    assert got.dtype == np.uint8 and got.shape == (40, 60, 3) and abs(int(got[5, 5, 0]) - 194) <= 1
    assert tuple(got[0, 0]) == (255, 0, 0)
    gray = ds._to_bgr8(np.full((5, 5), 30000, np.uint16))
    assert gray.shape == (5, 5, 3) and gray.dtype == np.uint8
    rgba = ds._to_bgr8(np.zeros((5, 5, 4), np.uint8))
    assert rgba.shape == (5, 5, 3)
    assert ds.MAX_PIXELS > 557_000_000                             # a 2400-dpi colour A4 still opens


def test_sharpening_follows_the_resolution():
    import cv2
    import numpy as np
    from udp import docscan as ds
    img = np.full((400, 400, 3), 230, np.uint8)
    cv2.line(img, (0, 200), (399, 200), (30, 30, 30), 8)
    low, high = ds.sharpen(img, 0.6, 1.0), ds.sharpen(img, 0.6, 4.0)
    # at 1200 dpi the halo is four times as wide: the pixels a little away from the line are changed too
    assert np.abs(high[185].astype(int) - img[185]).max() > np.abs(low[185].astype(int) - img[185]).max()


# ================================================================== the retouch brush
def _paper(shape=(300, 400), bgr=(190, 226, 240), spread=3.0, seed=1):
    import numpy as np
    rng = np.random.default_rng(seed)
    img = np.clip(np.array(bgr, np.float32) + rng.normal(0, spread, shape + (3,)), 0, 255).astype(np.uint8)
    return img


def test_retouch_matches_the_paper_and_leaves_no_trace():
    import cv2
    import numpy as np
    from udp import docscan as ds
    img = _paper()
    cv2.putText(img, "SMUDGE", (100, 170), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (40, 40, 40), 5)
    stroke = {"pts": [[0.22, 0.5], [0.72, 0.5]], "r": 0.07}
    region = (slice(135, 165), slice(110, 270))
    # paper colour: the cream of the page around the stroke, with its grain
    out = ds.apply_strokes(img, [dict(stroke, mode="paper")])
    patch = out[region].reshape(-1, 3).astype(float)
    assert np.all(np.abs(patch.mean(axis=0) - (190, 226, 240)) < 4)
    assert 1.5 < patch.std(axis=0).mean() < 5.0                    # not a flat patch
    # heal: also gone and paper-like
    healed = ds.apply_strokes(img, [dict(stroke, mode="heal")])
    hp = healed[region].reshape(-1, 3).astype(float)
    assert np.all(np.abs(hp.mean(axis=0) - (190, 226, 240)) < 8) and hp.min() > 120
    # white: pure white (as before) – and old strokes without a mode stay white
    white = ds.apply_strokes(img, [dict(stroke, mode="white")])
    assert white[150, 190].tolist() == [255, 255, 255]
    assert ds.apply_strokes(img, [stroke])[150, 190].tolist() == [255, 255, 255]
    # a picked colour
    picked = ds.apply_strokes(img, [dict(stroke, mode="colour", colour=[10, 120, 200])])
    assert picked[150, 190].tolist() == [10, 120, 200]
    assert ds.apply_strokes(img, [dict(stroke, colour=[10, 120, 200])])[150, 190].tolist() == [10, 120, 200]
    # outside the stroke nothing changes
    assert np.array_equal(out[:60], img[:60]) and np.array_equal(healed[:60], img[:60])
    # the paper colour ignores the ink in the ring
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.circle(mask, (200, 150), 20, 255, -1)
    assert np.all(np.abs(np.array(ds.paper_colour(img, mask, 30)) - (190, 226, 240)) < 4)
    assert set(ds.WHITEOUT_MODES) == {"paper", "heal", "colour", "white"}


# ================================================================== saving
def test_pdf_real_size_lossless_and_full_colour(tmp_path):
    import cv2
    import numpy as np
    import pymupdf as fitz
    from udp import docscan as ds
    photo = np.full((1200, 1800, 3), (40, 120, 220), np.uint8)     # 6 × 4 in at 300 dpi
    cv2.putText(photo, "red text", (100, 600), cv2.FONT_HERSHEY_SIMPLEX, 4, (0, 0, 255), 8)
    p = str(tmp_path / "photo.png")
    cv2.imwrite(p, photo)
    page = ds.Page(src=p, dpi=300)
    assert ds.page_points(page, 1800, 1200) == (432.0, 288.0)
    assert ds.page_points(ds.Page(src=p), 1000, 2000) == (595.0, 1190.0)       # resolution not known: A4 width
    out = ds.save_pdf([page], str(tmp_path / "a.pdf"), "fit", quality=ds.LOSSLESS)
    d = fitz.open(out)
    assert round(d[0].rect.width) == 432 and round(d[0].rect.height) == 288
    info = d.extract_image(d[0].get_images()[0][0])
    assert info["ext"] == "png"
    back = cv2.imdecode(np.frombuffer(info["image"], np.uint8), cv2.IMREAD_COLOR)
    assert np.array_equal(back, photo)                             # no loss at all
    d.close()
    out2 = ds.save_pdf([page], str(tmp_path / "b.pdf"), "fit", quality=92)
    d = fitz.open(out2)
    data = d.extract_image(d[0].get_images()[0][0])["image"]
    from io import BytesIO

    from PIL import Image
    im = Image.open(BytesIO(data))
    assert im.format == "JPEG"
    from PIL import JpegImagePlugin
    assert JpegImagePlugin.get_sampling(im) == 0                   # 4:4:4 – sharp coloured text
    d.close()


# ================================================================== the scanner
def test_wia_resolution_is_used_and_reported(monkeypatch, tmp_path):
    from udp import scanner
    out = tmp_path / "scans"
    out.mkdir()
    page = out / "scan_1.png"
    page.write_bytes(b"x")
    monkeypatch.setattr(scanner, "available", lambda: True)
    asked = []

    def run(args, timeout=0):
        asked.append(args)
        return f"DPI\t2400\t1200\nPAGE\t{page}\t1200\n"
    monkeypatch.setattr(scanner, "_run_script", run)
    info = {}
    assert scanner.scan(str(out), "flatbed", 2400, "colour", area="custom", custom=(152.4, 101.6),
                        info=info) == [str(page)]
    a = asked[0]
    assert a[a.index("-Dpi") + 1] == "2400" and a[a.index("-AreaW") + 1] == "152.4" and \
        a[a.index("-AreaH") + 1] == "101.6"
    assert info == {"asked": 2400, "dpi": 1200}
    # the scan window: the app's resolution goes in too, the area is the window's
    info = {}
    monkeypatch.setattr(scanner, "_run_script", lambda args, timeout=0: (asked.append(args),
                                                                        f"DPI\t600\t600\nPAGE\t{page}\n")[1])
    scanner.scan(str(out), "dialog", 600, area="a4", info=info)
    assert "-AreaW" not in asked[-1] and asked[-1][asked[-1].index("-Dpi") + 1] == "600" and info["dpi"] == 600
    # the script itself: the window's own resolution is replaced, the value read back
    assert "ShowSelectItems" in scanner.SCRIPT and "function UseDpi" in scanner.SCRIPT and \
        "HorizontalResolution" in scanner.SCRIPT
    assert 2400 in scanner.DPIS and 4800 in scanner.DPIS
    assert round(scanner.megapixels(2400, "a4")) == 557 and round(scanner.megapixels(1200, "photo6x4")) == 35
    assert scanner.megapixels(600, "custom", (25.4, 25.4)) == pytest.approx(0.36)


def test_network_scanner_reports_its_real_resolution(monkeypatch, tmp_path):
    from udp import escl
    sc = escl.Scanner(name="x", base="http://192.168.1.40/eSCL/", resolutions=[300, 600, 1200])

    class Stop(Exception):
        pass

    def no_network(*_a, **_k):
        raise Stop()
    monkeypatch.setattr(escl, "_client", no_network)
    info = {}
    with pytest.raises(Stop):
        escl.scan(sc, str(tmp_path), "Platen", 2400, info=info)
    assert info == {"asked": 2400, "dpi": 1200} and escl.MAX_PAGE >= 2 * 1024 ** 3


def test_scan_tool_resolutions_sizes_and_the_eyedropper(app, settings, tmp_path, monkeypatch):  # noqa: F811
    import numpy as np
    from udp import docscan as ds
    from udp import scanner
    monkeypatch.setenv("UDP_NO_DIALOGS", "1")
    page, t = _scan_tool(app, settings, tmp_path, 1)
    dpis = [t.dpi.itemData(i) for i in range(t.dpi.count())]
    assert 1200 in dpis and 2400 in dpis and 4800 in dpis
    areas = [t.area.itemData(i) for i in range(t.area.count())]
    assert "photo6x4" in areas and "custom" in areas
    assert t.scan_size_ok(2400, "a4")                                  # big – asked (not here: no dialogs)
    assert not t.scan_size_ok(4800, "a4") and "too big" in t.result.msg.text()
    t.custom_area = (35.0, 24.0)                                       # a slide
    assert t.scan_size_ok(4800, "custom")
    # the eyedropper: a colour from the page, then strokes with it
    pg = t.pages[0]
    t._start_pick()
    assert t.canvas.picking
    t._picked(0.1, 0.1)                                                # white paper of the test page
    assert t.picked_bgr == (255, 255, 255) and t.brush_mode == "colour" and t.erase_b.isChecked()
    t.picked_bgr = (12, 34, 56)
    t._stroke([[0.5, 0.5], [0.6, 0.5]], 0.01)
    assert pg.strokes[-1]["mode"] == "colour" and pg.strokes[-1]["colour"] == [12, 34, 56]
    t._set_brush("heal")                                               # (Phase 70: the Eraser's right-click)
    t._stroke([[0.5, 0.6]], 0.01)
    assert pg.strokes[-1] == {"pts": [[0.5, 0.6]], "r": 0.01, "mode": "heal"}
    img = ds.render(pg, 600)
    assert img.shape[2] == 3 and np.isfinite(img).all()
    # a scan the scanner made at a lower resolution than asked: said so, the real resolution kept
    made = os.path.join(str(tmp_path), "scan.png")
    import cv2
    cv2.imwrite(made, np.full((700, 500, 3), 240, np.uint8))
    monkeypatch.setattr(scanner, "available", lambda: True)

    def fake(out, mode, dpi, colour, info=None, **_k):
        info.update(asked=dpi, dpi=1200)
        return [made]
    monkeypatch.setattr(scanner, "scan", fake)
    t.source.clear()
    t.source.addItem("Flatbed", ("wia", "flatbed"))
    t.dpi.setCurrentIndex(t.dpi.findData(2400))
    t.area.setCurrentIndex(t.area.findData("photo6x4"))
    n = len(t.pages)
    t.scan()
    assert wait(app, lambda: len(t.pages) == n + 1, 30), t.result.msg.text()
    assert t.pages[-1].dpi == 1200 and t.pages[-1].preset == "original" and t.last_scan_dpi == 1200
    assert "1200 dpi" in t.scan_note
    assert wait(app, lambda: "1200 dpi" in t.result.msg.text(), 10), t.result.msg.text()
    page.close()


# ================================================================== printing exactly these pages
def test_print_page_choices():
    from udp.gui import printing as pr
    assert pr.chosen_pages("all", 5) == [0, 1, 2, 3, 4]
    assert pr.chosen_pages("current", 5, 3) == [3]
    assert pr.chosen_pages("odd", 5) == [0, 2, 4] and pr.chosen_pages("even", 5) == [1, 3]
    assert pr.chosen_pages("custom", 10, custom="1-3, 7, 9-") == [0, 1, 2, 6, 8, 9]
    assert pr.chosen_pages("custom", 10, custom="nonsense") == []
    assert pr.chosen_pages("odd", 5, reverse=True) == [4, 2, 0]
    from PySide6.QtCore import QRectF
    two = pr.cells(QRectF(0, 0, 1000, 700), 2)
    assert len(two) == 2 and two[0].width() < 500 and two[0].height() == 700        # side by side when wide
    tall = pr.cells(QRectF(0, 0, 700, 1000), 2)
    assert tall[0].height() < 500 and tall[1].y() > 500                              # one above the other
    four = pr.cells(QRectF(0, 0, 700, 1000), 4)
    assert len(four) == 4 and four[3].x() > 350 and four[3].y() > 500


def test_print_preview_and_printing_use_exactly_the_chosen_pages(app, tmp_path, monkeypatch):  # noqa: F811
    import pymupdf as fitz
    from PySide6.QtPrintSupport import QPrinter
    from udp.gui import printing as pr
    doc = _pdf(6)
    # render: 2 per sheet → 5 pages on 3 sheets; the PDF printer shows the sheets
    pdfp = QPrinter(QPrinter.HighResolution)
    pdfp.setOutputFormat(QPrinter.PdfFormat)
    pdfp.setOutputFileName(str(tmp_path / "out.pdf"))
    assert pr.render(pdfp, doc, [0, 1, 2, 3, 4], dpi=50, per_sheet=2) == 5
    out = fitz.open(str(tmp_path / "out.pdf"))
    assert out.page_count == 3
    out.close()
    pdfp = QPrinter(QPrinter.HighResolution)
    pdfp.setOutputFormat(QPrinter.PdfFormat)
    pdfp.setOutputFileName(str(tmp_path / "rev.pdf"))
    pr.render(pdfp, doc, pr.chosen_pages("even", 6, reverse=True), dpi=50)
    out = fitz.open(str(tmp_path / "rev.pdf"))
    assert out.page_count == 3
    out.close()
    # the preview's bar: the choice reaches the state, and the paint function draws only those pages
    state = {"scaling": "fit", "colour": "colour", "printed": 0}
    drawn = []
    pv = pr.make_preview(None, QPrinter(QPrinter.HighResolution), "t", state,
                         lambda p: drawn.append(pr.chosen_pages(state["pages"], 6, 2, state["custom"],
                                                                state["reverse"])), 6, 2)
    assert state["pages"] == "all" and "6 pages on 6 sheets" in pv.info_label.text()
    pv.pages_box.setCurrentIndex(pv.pages_box.findData("current"))
    assert state["pages"] == "current" and "1 page on 1 sheet" in pv.info_label.text()
    pv.pages_box.setCurrentIndex(pv.pages_box.findData("custom"))
    assert pv.custom_box.isEnabled()
    pv.custom_box.setText("2-4, 6")
    assert state["custom"] == "2-4, 6"
    pv.per_sheet_box.setCurrentIndex(pv.per_sheet_box.findData(2))
    pv.reverse_box.setChecked(True)
    assert state["per_sheet"] == 2 and state["reverse"] and "4 pages on 2 sheets" in pv.info_label.text()
    pv.preview_widget.updatePreview()
    assert drawn and drawn[-1] == [5, 3, 2, 1]
    pv.custom_box.setText("99")
    pv.custom_box.editingFinished.emit()
    assert "Type the pages" in pv.info_label.text()
    pv.close()
    # print_document: what really comes out (the preview and the printer replaced)
    printed = []
    monkeypatch.setattr(pr, "make_preview", lambda parent, printer, title, st, paint, count=0, current=0:
                        _FakePreview(st, paint, printer))
    monkeypatch.setattr(pr, "render", lambda p, d, pages, *a, **k: printed.append((pages, k.get("per_sheet"))) or
                        len(pages))
    _FakePreview.choice = {"pages": "odd", "reverse": True, "per_sheet": 4}
    pr.print_document(None, doc, 0, "t")
    assert printed and printed[-1] == ([4, 2, 0], 4)


class _FakePreview:
    """Stands in for the print preview: sets the bar's choice, then "presses Print" on a PDF printer."""
    choice: dict = {}

    def __init__(self, state, paint, printer):
        self.state, self.paint, self.printer = state, paint, printer

    def exec(self):
        self.state.update(self.choice)
        self.printer.setOutputFormat(self.printer.OutputFormat.PdfFormat)
        self.printer.setOutputFileName(os.devnull if os.name != "nt" else "NUL")
        self.paint(self.printer)
        return 1


# ================================================================== the last folder
def test_open_windows_start_in_the_last_folder(settings, tmp_path, monkeypatch):
    from udp import config
    monkeypatch.setattr(config, "load", lambda: settings)
    monkeypatch.setattr(config, "save", lambda s=None: None)
    assert config.last_folder() == ""
    f = tmp_path / "letters" / "a.pdf"
    f.parent.mkdir()
    f.write_bytes(b"%PDF")
    config.remember_folder([str(f)])
    assert settings.pdf_last_dir == str(f.parent) and config.last_folder() == str(f.parent)
    config.remember_folder("")
    config.remember_folder([])
    assert config.last_folder() == str(f.parent)
    settings.pdf_last_dir = str(tmp_path / "gone")
    assert config.last_folder() == ""                                  # a folder that isn't there any more
    assert "pdf_last_dir" in config.Settings().to_disk()
