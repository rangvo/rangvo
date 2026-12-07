"""Phase 28: editing the text of scanned pages and of pictures (udp/scan_edit.py).

The scans here are made like real ones: text is drawn, rendered to a 200-dpi JPEG-like picture and that picture
alone becomes the page – so there is no text in the PDF, only pixels."""
import os
import time

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import pdf_edit as pe  # noqa: E402
from udp import pdf_jobs, scan_edit  # noqa: E402

needs_tess = pytest.mark.skipif(not any(os.path.exists(os.path.join(d, "eng.traineddata"))
                                        for d in ["/usr/share/tesseract-ocr/5/tessdata",
                                                  "/usr/share/tesseract-ocr/4.00/tessdata",
                                                  r"C:\Program Files\Tesseract-OCR\tessdata",
                                                  os.environ.get("TESSDATA_PREFIX", "-")]),
                                reason="no English language file for OCR")

LINES = [("Fee of Rs 100 is payable by every candidate", False),
         ("Note: The closing date is 26 September", True),
         ("Online payment directly to the bank account", False)]


def make_scan(path, rotate=0, blur=0.0, dpi=200, words=LINES):
    """A scanned page: Helvetica text (one bold line) on slightly grey paper, only as a picture."""
    src = fitz.open()
    p = src.new_page(width=596, height=842)
    p.draw_rect(p.rect, color=None, fill=(0.97, 0.97, 0.96))
    y = 120
    for text, bold in words:
        p.insert_text((72, y), text, fontname="hebo" if bold else "helv", fontsize=12, color=(0.25, 0.25, 0.27))
        y += 30
    pix = p.get_pixmap(dpi=dpi)
    data = pix.tobytes("jpg", jpg_quality=85)
    if blur:
        import cv2
        import numpy as np
        a = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        a = cv2.GaussianBlur(a, (0, 0), blur)
        data = cv2.imencode(".jpg", a, [cv2.IMWRITE_JPEG_QUALITY, 60])[1].tobytes()
    scan = fitz.open()
    if rotate:                         # stored sideways with /Rotate, shown upright (as scanners often do)
        sp = scan.new_page(width=842, height=596)
        sp.set_rotation(rotate)
        r = sp.rect * sp.derotation_matrix
        r.normalize()
        sp.insert_image(r, stream=data, rotate=rotate)
    else:
        sp = scan.new_page(width=596, height=842)
        sp.insert_image(sp.rect, stream=data)
    scan.save(str(path))
    return str(path)


def pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_reading(app, tool, secs=120):
    end = time.time() + secs
    pump(app, 0.1)
    while time.time() < end and tool._scan_busy:
        pump(app, 0.05)
    pump(app, 0.1)
    return tool.result.msg.text()


def read(doc, pno=0, area=None, tmp=None):
    """recognise() + add_lines(), the way the editor does it (but in this process)."""
    one = fitz.open()
    one.insert_pdf(doc, from_page=pno, to_page=pno)
    p = os.path.join(str(tmp), f"one_{time.monotonic_ns()}.pdf")
    one.save(p)
    res = scan_edit.recognise(p, 0, area=area)
    return res, scan_edit.add_lines(doc, pno, res)


def line(doc, start, pno=0):
    return next(b for b in pe.text_blocks(doc, pno) if b.text.startswith(start))


def same(a: bytes, b: bytes) -> bool:
    import numpy as np
    x, y = np.frombuffer(a, np.uint8).astype(int), np.frombuffer(b, np.uint8).astype(int)
    return x.shape == y.shape and np.abs(x - y).max() <= 8 and np.abs(x - y).mean() < 1.0


def ink(doc, rect, pno=0, dpi=150):
    pix = doc[pno].get_pixmap(clip=rect, dpi=dpi, colorspace=fitz.csGRAY)
    return pix.samples


# ------------------------------------------------------------------ no OCR needed
def test_scan_detection_and_invisible_text(tmp_path):
    d = fitz.open(make_scan(tmp_path / "s.pdf"))
    assert scan_edit.is_scanned_page(d, 0)
    # a "searchable" scan: invisible text over the picture is not where you see it – not offered for editing
    d[0].insert_text((72, 120), "hidden words", render_mode=3)
    assert scan_edit.is_scanned_page(d, 0)
    assert not [b for b in pe.text_blocks(d, 0) if "hidden" in b.text]
    t = fitz.open()
    t.new_page().insert_text((72, 72), "A normal page with real text that can be edited directly." * 2)
    assert not scan_edit.is_scanned_page(t, 0)


def test_store_survives_save_and_turning(tmp_path):
    d = fitz.open(make_scan(tmp_path / "s.pdf"))
    found = {"area": [0, 0, 596, 842], "rot": 0, "lines": [
        {"rect": [72, 110, 300, 124], "base": 120, "top": 111, "bottom": 123, "size": 12, "font": "Arial",
         "serif": False, "mono": False, "ink": "#404045", "paper": "#f7f7f5", "inkv": 64, "paperv": 246,
         "gap": 3.3, "align": "left", "z": 2.78, "full": 0,
         "words": [{"t": "Fee", "x": [72, 92], "b": 0, "k": "img"}, {"t": "हिंदी", "x": [96, 130], "b": 0, "k": "img"}]}]}
    assert scan_edit.add_lines(d, 0, found) == 1
    again = fitz.open("pdf", d.tobytes(garbage=3, deflate=True))
    lines = scan_edit.load(again, 0)
    assert lines[0]["words"][1]["t"] == "हिंदी" and lines[0]["id"] == 1
    blk = pe.text_blocks(again, 0)
    assert len(blk) == 1 and blk[0].scan == 1 and blk[0].text == "Fee हिंदी"
    assert pe.hit(again, 0, 80, 115).scan == 1                    # a click finds the line, not the picture
    again[0].set_rotation(90)
    assert scan_edit.load(again, 0) == []                         # turned afterwards: positions no longer fit
    assert "scan_read" in pdf_jobs.JOBS and "scan_read" in pdf_jobs.WITH_PROGRESS


# ------------------------------------------------------------------ recognising
@needs_tess
def test_recognise_finds_lines_size_font_and_bold(tmp_path, settings):
    d = fitz.open(make_scan(tmp_path / "s.pdf"))
    res, n = read(d, tmp=tmp_path)
    assert n == 3, [ln["words"] for ln in res["lines"]]
    texts = [" ".join(w["t"] for w in ln["words"]) for ln in res["lines"]]
    assert texts[0] == LINES[0][0] and texts[2] == LINES[2][0]
    for ln in res["lines"]:
        assert ln["font"] in ("Arial", "Liberation Sans") and abs(ln["size"] - 12) <= 0.75, (ln["size"], ln["font"])   # (Phase 104: named – Helvetica's twin on this PC)
        assert abs(ln["base"] - (120 + 30 * res["lines"].index(ln))) < 1.0       # the baseline, to a point
    assert all(w["b"] for w in res["lines"][1]["words"])                         # the bold line
    assert not any(w["b"] for w in res["lines"][0]["words"])
    assert res["lines"][0]["ink"] < "#55" and res["lines"][0]["paper"] > "#ee"  # dark ink, light paper


@needs_tess
def test_edit_one_word_keeps_everything_else(tmp_path, settings):
    path = make_scan(tmp_path / "s.pdf")
    s = pe.EditSession(path)
    read(s.doc, tmp=tmp_path)
    b = line(s.doc, "Fee of Rs")
    words = scan_edit.load(s.doc, 0)[0]["words"]
    before_left = ink(s.doc, fitz.Rect(words[0]["x"][0] - 1, 108, words[2]["x"][1] + 0.2, 126))
    before_other = ink(s.doc, fitz.Rect(60, 140, 500, 186))
    s.checkpoint()
    pe.replace_text(s.doc, b, b.text.replace("100", "2500"))
    # the words before the change and the other lines are untouched (the scan picture is saved again as JPEG,
    # which moves a pixel by a shade or two at most – invisible)
    assert same(ink(s.doc, fitz.Rect(words[0]["x"][0] - 1, 108, words[2]["x"][1] + 0.2, 126)), before_left)
    assert same(ink(s.doc, fitz.Rect(60, 140, 500, 186)), before_other)
    # the old "100" is really gone from the scan picture, not just covered: the page has one picture only
    assert len(s.doc[0].get_images()) == 1 and scan_edit.last_route == "in place"
    # the new word is real text, on the line's baseline, in the matched font and size
    spans = [sp for bl in s.doc[0].get_text("dict")["blocks"] for ln in bl.get("lines", []) for sp in ln["spans"]
             if sp["text"].strip()]
    typed = [sp for sp in spans if sp["text"] == "2500"]
    assert len(typed) == 1 and abs(typed[0]["origin"][1] - 120) < 1.0 and abs(typed[0]["size"] - 12) < 0.8
    # the editor now shows the changed line (and only once)
    after = [x for x in pe.text_blocks(s.doc, 0) if "payable" in x.text]
    assert len(after) == 1 and after[0].text == "Fee of Rs 2500 is payable by every candidate"
    # the moved words are still the scan's own pixels, the old "100" is gone: read it again to check
    out = tmp_path / "e.pdf"
    s.save_as(str(out))
    res2 = scan_edit.recognise(str(out), 0)
    txt = [" ".join(w["t"] for w in ln["words"]) for ln in res2["lines"]]
    assert "Fee of Rs 2500 is payable by every candidate" in txt, txt
    # undo brings back the scan exactly
    s.undo()
    assert line(s.doc, "Fee of Rs").text == LINES[0][0]


@needs_tess
def test_delete_move_restyle_and_errors(tmp_path, settings):
    d = fitz.open(make_scan(tmp_path / "s.pdf"))
    read(d, tmp=tmp_path)
    # a new word in a bold line is bold
    b = line(d, "Note:")
    pe.replace_text(d, b, b.text.replace("26", "30"))
    typed = [sp for bl in d[0].get_text("dict")["blocks"] for ln in bl.get("lines", []) for sp in ln["spans"]
             if sp["text"] == "30"]
    assert typed and (typed[0]["flags"] & 16 or "bold" in typed[0]["font"].lower())
    # line breaks aren't allowed in a scanned line; too long for the page is refused before anything changes
    b = line(d, "Online")
    with pytest.raises(ValueError, match="one line at a time"):
        pe.replace_text(d, b, "two\nlines")
    with pytest.raises(ValueError, match="doesn't fit"):
        pe.replace_text(d, b, b.text + " and a very long tail" * 6)
    # restyle: another size re-types the whole line, as real text
    pe.replace_text(d, b, b.text, size=16)
    got = [sp for bl in d[0].get_text("dict")["blocks"] for ln in bl.get("lines", []) for sp in ln["spans"]
           if sp["text"].strip().startswith("Online")]
    assert got and abs(got[0]["size"] - 16) < 0.1
    # delete a whole line: gone from the editor and from the page
    b = line(d, "Fee of Rs")
    pe.replace_text(d, b, "")
    assert not [x for x in pe.text_blocks(d, 0) if "payable" in x.text]
    p = tmp_path / "d.pdf"
    d.save(str(p))
    res = scan_edit.recognise(str(p), 0)
    assert not any("payable" in w["t"] for ln in res["lines"] for w in ln["words"])
    # find & replace works on recognised lines too
    n, problems = pe.find_replace(d, "September", "October")
    assert n == 1 and not problems and "October" in line(d, "Note:").text


@needs_tess
def test_drag_moves_the_line(tmp_path, settings):
    d = fitz.open(make_scan(tmp_path / "s.pdf"))
    read(d, tmp=tmp_path)
    b = line(d, "Online")
    r = fitz.Rect(b.box)
    pe.replace_text(d, b, b.text, frame=tuple(r + (0, 200, 0, 200)))
    moved = line(d, "Online")
    assert abs(moved.rect[1] - (r.y0 + 200)) < 1.5
    assert ink(d, fitz.Rect(r.x0, r.y0 - 1, r.x1, r.y1 + 1)) != ink(fitz.open(str(tmp_path / "s.pdf")),
                                                                    fitz.Rect(r.x0, r.y0 - 1, r.x1, r.y1 + 1))
    p = tmp_path / "m.pdf"
    d.save(str(p))
    res = scan_edit.recognise(str(p), 0)
    found = [ln for ln in res["lines"] if ln["words"][0]["t"] == "Online"]
    assert found and abs(found[0]["base"] - (180 + 200)) < 1.5     # the words' own pixels, 200 pt lower


@needs_tess
def test_turned_page(tmp_path, settings):
    d = fitz.open(make_scan(tmp_path / "s.pdf", rotate=90))
    res, n = read(d, tmp=tmp_path)
    assert n == 3 and res["rot"] == 90
    b = line(d, "Fee of Rs")
    page_box = fitz.Rect(b.rect)
    assert page_box.height > page_box.width                     # unrotated coordinates: the line is upright
    pe.replace_text(d, b, b.text.replace("100", "777"))
    p = tmp_path / "r.pdf"
    d.save(str(p))
    res2 = scan_edit.recognise(str(p), 0)
    txt = [" ".join(w["t"] for w in ln["words"]) for ln in res2["lines"]]
    assert "Fee of Rs 777 is payable by every candidate" in txt, txt


@needs_tess
def test_picture_on_a_normal_page(tmp_path, settings):
    scan = fitz.open(make_scan(tmp_path / "s.pdf"))
    pic = scan[0].get_pixmap(clip=fitz.Rect(60, 100, 400, 160), dpi=150)
    d = fitz.open()
    p = d.new_page(width=596, height=842)
    p.insert_text((72, 60), "Real text above the picture", fontsize=11)
    p.insert_image(fitz.Rect(72, 300, 412, 360), stream=pic.tobytes("png"))
    assert not scan_edit.is_scanned_page(d, 0)
    res, n = read(d, area=(72, 300, 412, 360), tmp=tmp_path)
    assert n >= 2
    assert all(300 <= ln["rect"][1] and ln["rect"][3] <= 360 for ln in res["lines"])
    b = line(d, "Fee of Rs")
    pe.replace_text(d, b, b.text.replace("payable", "due"))
    assert line(d, "Fee of Rs").text == "Fee of Rs 100 is due by every candidate"
    assert any("Real text above" in x.text for x in pe.text_blocks(d, 0) if not x.scan)


@needs_tess
def test_blurry_scan_is_still_read(tmp_path, settings):
    d = fitz.open(make_scan(tmp_path / "s.pdf", blur=1.6, dpi=110))
    res, n = read(d, tmp=tmp_path)
    words = [w["t"] for ln in res["lines"] for w in ln["words"]]
    want = " ".join(t for t, _b in LINES).split()
    right = sum(1 for w in want if w in words)
    assert right >= 0.7 * len(want), (res["tried"], words)
    assert res["sharpness"] < 0.45 and len(res["tried"]) >= 2       # blurry: read more than one way


@needs_tess
def test_editor_reads_a_scan_and_edits_it(app, tmp_path, settings):
    from udp.gui.pdf_page import PdfToolsPage
    src = make_scan(tmp_path / "s.pdf")
    page = PdfToolsPage(settings)
    ed = page.show_tool("edit")
    ed.open_path(src)
    pump(app, 0.3)
    assert not ed.scan_bar.isHidden() and "This page is a scan" in ed.scan_msg.text()
    ed._clicked(200, 115)                                    # before: only the picture is there
    assert ed.sel is None                                     # (Phase 73: the scan's paper is empty space)
    from udp import page_objects as po
    ed._select(pe.images(ed.session.doc, 0)[0], apply=False)  # (the whole scan: from the list / right-click)
    assert isinstance(ed.sel, pe.ImageItem) and ed._backdrop(ed.sel) and not ed.i_ocr.isHidden()
    assert po.scan_base(ed.session.doc, 0) is not None
    ed._read_scan(None)
    msg = wait_reading(app, ed)
    assert "Found 3 line" in msg, msg
    assert "recognised" in ed.scan_msg.text() and ed.scan_b.text() == "Read again"
    assert not ed.view.canvas.overlays and scan_edit.has_lines(ed.session.doc, 0)   # (Phase 97: no green boxes)
    ed._clicked(200, 115)
    assert ed.sel.scan and ed.props.currentIndex() == 1 and "Recognised in the scan" in ed.t_info.text()
    assert ed.t_font.itemText(0) in ("Matched: Arial", "Matched: Liberation Sans")
    ed.t_text.setPlainText(ed.sel.text.replace("100", "350"))
    assert ed._apply_text()
    assert "350" in line(ed.session.doc, "Fee of Rs").text
    ed._undo()
    assert "100" in line(ed.session.doc, "Fee of Rs").text
    ed._undo()                                               # and before the reading
    assert not scan_edit.has_lines(ed.session.doc, 0)
    ed.session.dirty = False
    page.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def test_requirements_list_the_dictionary():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    req = open(os.path.join(root, "requirements.txt"), encoding="utf-8").read()
    assert "pyspellchecker" in req and "opencv-python-headless" in req


@needs_tess
def test_shared_picture_is_only_covered_and_says_so(tmp_path, settings):
    d = fitz.open(make_scan(tmp_path / "s.pdf"))
    d.fullcopy_page(0)                      # the same scan picture on two pages: it can't be changed in place
    read(d, tmp=tmp_path)
    b = line(d, "Fee of Rs")
    pe.replace_text(d, b, b.text.replace("100", "900"))
    assert scan_edit.last_route == "covered"
    assert len(d[0].get_image_info()) > 1 and len(d[1].get_image_info()) == 1   # page 2 untouched
    p = tmp_path / "c.pdf"
    d.save(str(p))
    txt = [" ".join(w["t"] for w in ln["words"]) for ln in scan_edit.recognise(str(p), 0)["lines"]]
    assert "Fee of Rs 900 is payable by every candidate" in txt, txt
