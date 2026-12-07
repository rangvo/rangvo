"""Handwriting OCR (PP-OCR through RapidOCR) on real handwritten pages.

Samples: tests/data/handwriting – from github.com/githubharald/HTRPipeline and SimpleHTR (MIT)."""
import difflib
import os
import re
import time
from pathlib import Path

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import handwriting as hw  # noqa: E402

DATA = Path(__file__).parent / "data" / "handwriting"
TRUTH = {
    "sample_1.png": "This is a handwritten text recognition pipeline that operates on scanned pages and applies "
                    "the following operations Detect words Read words",
    "sample_2.png": "The doorman turned his attention to the next red-eyed emerger from the dark; and we went on "
                    "together to the station, the children silent because of the cruelty of the world. Finally "
                    "Catherine said, her eyes wet again: 'I think its all absolutely beastly, and I can't bear to "
                    "think about it.' And Philip said: 'But we've got to think about it, don't you see, because if "
                    "we don't it'll just go on and on, don't you see?'",
    "line.png": "or work on line level",
}
needs_engine = pytest.mark.skipif(not hw.available(), reason="rapidocr / onnxruntime not installed")
TESS = "/usr/share/tesseract-ocr/5/tessdata"


def words_right(ref: str, hyp: str) -> float:
    def toks(t):
        return re.sub(r"[^\w\s']", " ", t.lower()).split()
    r, h = toks(ref), toks(hyp)
    sm = difflib.SequenceMatcher(None, r, h, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks()) / len(r)


def char_errors(ref: str, hyp: str) -> float:
    def n(t):
        return " ".join(t.lower().split())
    return 1 - difflib.SequenceMatcher(None, n(ref), n(hyp), autojunk=False).ratio()


def _img(name):
    import cv2
    return cv2.imread(str(DATA / name))


@needs_engine
def test_reads_real_handwriting_much_better_than_tesseract():
    results = {}
    for name, truth in TRUTH.items():
        lines, turn = hw.recognise(_img(name))
        text = " ".join(ln.text for ln in lines)
        results[name] = (words_right(truth, text), char_errors(truth, text), turn)
    assert results["sample_2.png"][0] >= 0.75 and results["sample_2.png"][1] <= 0.08
    assert results["sample_1.png"][0] >= 0.6 and results["sample_1.png"][1] <= 0.12
    assert results["line.png"][0] >= 0.8                          # in reading order (it used to put "on" last)
    assert all(r[2] == 0 for r in results.values())
    if os.path.exists(os.path.join(TESS, "eng.traineddata")):    # the engine for print, on the same page
        doc = fitz.open()
        pg = doc.new_page(width=2116, height=2016)
        pg.insert_image(pg.rect, filename=str(DATA / "sample_2.png"))
        tp = pg.get_textpage_ocr(language="eng", dpi=72, full=True, tessdata=TESS)
        tess = words_right(TRUTH["sample_2.png"], pg.get_text(textpage=tp))
        assert tess < 0.5 and results["sample_2.png"][0] > tess + 0.3


@needs_engine
def test_every_word_has_a_confidence_and_doubtful_lines_are_flagged():
    lines, _t = hw.recognise(_img("sample_1.png"))
    assert all(ln.words and all(0 <= w.score <= 1 for w in ln.words) for ln in lines)
    assert any(ln.doubtful for ln in lines) and any(not ln.doubtful for ln in lines)
    # misreadings the engine was sure of are caught by the dictionary, with the right word offered
    words = {w.text.strip(".:"): w for ln in lines for w in ln.words}
    if "operetes" in words:
        assert not words["operetes"].known and words["operetes"].suggestion == "operates"
    assert all(w.known for k, w in words.items() if k.lower() in ("this", "is", "handwritten", "words", "read"))
    plain, _t = hw.recognise(_img("sample_1.png"), spell=False)
    assert all(w.known for ln in plain for w in ln.words)


def test_dictionary_check():
    pytest.importorskip("spellchecker")
    ok = ["colour", "centre", "Recognised", "don't", "it'll", "red-eyed", "Catherine's", "OCR", "2026", "x",
          "(words)", "travelled", "“Hello,”"]
    assert all(hw.check_word(w)[0] for w in ok), [w for w in ok if not hw.check_word(w)[0]]
    assert hw.check_word("dhildren") == (False, "children")
    assert hw.check_word("Operstions:") == (False, "Operations:")
    assert hw.check_word("recognidiean")[0] is False
    assert hw.line_doubtful({"score": 0.99, "words": [{"text": "thet", "score": 1.0, "known": False}]})
    assert not hw.line_doubtful({"score": 0.99, "words": [{"text": "thet", "score": 1.0, "known": False}],
                                 "checked": True})
    assert not hw.line_doubtful({"score": 0.9, "words": [{"text": "the", "score": 0.9}]})   # older data


@needs_engine
def test_searchable_pdf_word_document_and_text(tmp_path, settings):
    from docx import Document
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_2.png")], str(tmp_path / "notes.pdf"))
    data = hw.read(src)
    n, doubtful = hw.stats(data)
    assert n >= 10 and data["pages"][0]["turn"] == 0
    out = hw.write_pdf(src, str(tmp_path / "notes_searchable.pdf"), data)
    page = fitz.open(out)[0]
    assert page.search_for("doorman") and page.search_for("Catherine")
    hit = page.search_for("doorman")[0]
    assert 120 < hit.x0 < 260 and hit.y0 < 80                    # over the written word (top left of the page)
    before = fitz.open(src)[0].get_pixmap(dpi=30).samples
    assert page.get_pixmap(dpi=30).samples == before              # looks exactly the same
    docx = hw.write_docx(str(tmp_path / "notes.docx"), data)
    d = Document(docx)
    text = " ".join(p.text for p in d.paragraphs)
    assert words_right(TRUTH["sample_2.png"], text) >= 0.75
    marked = [r.text for p in d.paragraphs for r in p.runs if r.font.highlight_color]
    assert (len(marked) > 0) == (doubtful > 0)                    # doubtful words are marked yellow
    txt = hw.write_text(str(tmp_path / "notes.txt"), data)
    assert "doorman" in open(txt, encoding="utf-8").read()


@needs_engine
def test_sideways_scan_is_turned_and_the_text_sits_on_the_words(tmp_path, settings):
    import cv2
    from udp.pdf_convert import images_to_pdf
    side = tmp_path / "side.png"
    cv2.imwrite(str(side), cv2.rotate(_img("sample_1.png"), cv2.ROTATE_90_CLOCKWISE))
    src = images_to_pdf([str(side)], str(tmp_path / "side.pdf"))
    data = hw.read(src)
    assert data["pages"][0]["turn"] == 90
    text = " ".join(ln["text"] for ln in data["pages"][0]["lines"])
    assert words_right(TRUTH["sample_1.png"], text) >= 0.6
    out = hw.write_pdf(src, str(tmp_path / "side_s.pdf"), data)
    pg = fitz.open(out)[0]
    r = pg.search_for("pipeline")
    assert r and r[0].height > r[0].width                         # the found word stands up, like the writing


@needs_engine
def test_ocr_tool_handwriting_with_review(app, settings, tmp_path, monkeypatch):
    from docx import Document
    from PySide6.QtWidgets import QLineEdit, QPushButton
    from udp.gui import pdf_page
    e = QLineEdit("pipeline thet operetes on")
    pdf_page.HandwritingReview.apply_fixes(e, [("thet", "that"), ("operetes", "operates")])
    assert e.text() == "pipeline that operates on"
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_1.png")], str(tmp_path / "pipeline.pdf"))
    page = pdf_page.PdfToolsPage(settings)
    oc = page.show_tool("ocr")
    oc.open_path(src)
    oc.writing.setCurrentIndex(oc.writing.findData("handwriting"))
    oc.reader.setCurrentIndex(oc.reader.findData("ppocr"))          # (the offline engine – no AI model here)
    assert not oc.langs.isEnabled() and not oc.review.isHidden()
    oc.out_kind.setCurrentIndex(oc.out_kind.findData("docx"))
    oc.review.setChecked(True)
    seen = {}

    def fake_exec(dlg):
        seen["rows"] = len(dlg.edits)
        buttons = [b for b in dlg.findChildren(QPushButton) if b.text() == "Use the suggestions"]
        seen["buttons"] = len(buttons)
        for e in dlg.edits.values():                  # the user corrects every doubtful line
            e.setText("and applies the following operations")
        return True
    monkeypatch.setattr(pdf_page.HandwritingReview, "exec", fake_exec)
    oc._run()
    end = time.time() + 120
    while time.time() < end and not oc.result.paths:
        app.processEvents()
        time.sleep(0.05)
    assert oc.result.paths, oc.result.msg.text()
    assert seen["rows"] >= 1 and seen["buttons"] >= 1 and settings.ocr_writing == "handwriting"
    d = Document(oc.result.paths[0])
    text = " ".join(p.text for p in d.paragraphs)
    assert "and applies the following operations" in text
    page.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


# ---------------------------------------------------------------- found in review
def test_text_layer_lands_on_the_writing_for_every_page_turn_and_box(tmp_path, monkeypatch):
    """Turned pages (/Rotate), pages whose MediaBox / CropBox don't start at 0,0, and pictures read turned."""
    import cv2
    import numpy as np

    def fake_put(page, text, box, scale):                 # a black box where the text would go
        x0, y0, x1, y1 = (v * scale for v in box)
        page.draw_rect(fitz.Rect(x0, y0, x1, y1), color=None, fill=(0, 0, 0))
    monkeypatch.setattr(hw, "_put", fake_put)
    turn_img = {0: None, 90: cv2.ROTATE_90_COUNTERCLOCKWISE, 270: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180}
    back = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 270: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180}

    def black(img):
        ys, xs = np.where(img[:, :, 0] < 128)
        return (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) if len(xs) else None

    def render(page, z):
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    wrong = []
    for mb, cb in (((0, 0, 400, 600), None), ((50, 70, 450, 670), None), ((0, 0, 400, 600), (30, 40, 330, 540))):
        for rot in (0, 90, 180, 270):
            d = fitz.open()
            pg = d.new_page(width=400, height=600)
            pg.set_mediabox(fitz.Rect(*mb))
            if cb:
                pg.set_cropbox(fitz.Rect(*cb))
            pg.set_rotation(rot)
            src = str(tmp_path / f"src_{rot}.pdf")
            d.save(src)
            d.close()
            img = render(fitz.open(src)[0], 2)
            for turn in (0, 90, 180, 270):
                timg = img if turn_img[turn] is None else cv2.rotate(img, turn_img[turn])
                h, w = timg.shape[:2]
                mark = np.full((h, w, 3), 255, np.uint8)
                mark[60:100, 40:200] = 0
                exp = black(mark if back[turn] is None else cv2.rotate(mark, back[turn]))
                data = {"pages": [{"pno": 0, "dpi": 144, "turn": turn, "img_w": w, "img_h": h,
                                   "lines": [{"text": "x", "score": 1, "box": (40, 60, 200, 100), "words": []}]}]}
                out = hw.write_pdf(src, str(tmp_path / "out.pdf"), data)
                got = black(render(fitz.open(out)[0], 2))
                if got is None or any(abs(a - b) > 2 for a, b in zip(got, exp)):
                    wrong.append((mb, cb, rot, turn, exp, got))
    assert not wrong, wrong


def test_text_outside_latin1_is_measured_right_and_the_font_is_not_repeated(tmp_path):
    from udp.pdf_convert import images_to_pdf
    import cv2
    import numpy as np
    srcs = []
    for i in range(5):
        p = tmp_path / f"p{i}.png"
        cv2.imwrite(str(p), np.full((600, 800, 3), 255, np.uint8))
        srcs.append(str(p))
    src = images_to_pdf(srcs, str(tmp_path / "five.pdf"))
    words = ["don’t", "€50", "中文字", "a–b", "café"]
    data = {"pages": [{"pno": i, "dpi": 72, "turn": 0, "img_w": 800, "img_h": 600,
                       "lines": [{"text": t, "score": 1, "box": (100, 100, 300, 140),
                                  "words": [{"text": t, "score": 1, "box": (100, 100, 300, 140)}]}]}
                      for i, t in enumerate(words)]}
    out = hw.write_pdf(src, str(tmp_path / "five_s.pdf"), data)
    doc = fitz.open(out)
    k = doc[0].rect.width / 800                            # page points per picture pixel
    for i, t in enumerate(words):
        assert doc[i].get_text().strip() == t
        r = doc[i].search_for(t)
        assert r and abs(r[0].x0 - 100 * k) < 8 and abs(r[0].x1 - 300 * k) < 12, (t, r)   # as wide as the word
    assert os.path.getsize(out) < 600_000                  # (the 4 MB font, cut down – not once per page)


@needs_engine
def test_upright_page_of_short_items_is_not_taken_for_a_turned_page():
    import cv2
    import numpy as np
    img = np.full((1100, 500, 3), 255, np.uint8)
    for i, t in enumerate(["1", "2", "3", "4", "5", "6", "7", "8", "9"]):
        cv2.putText(img, t, (60, 100 + i * 110), cv2.FONT_HERSHEY_SIMPLEX, 2.5, (0, 0, 0), 5)
    lines, turn = hw.recognise(img, spell=False)
    assert turn == 0 and len(lines) >= 6


def test_review_keeps_doubt_until_you_tick_or_edit(app, settings, tmp_path):
    import cv2
    from udp.gui import pdf_page
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "line.png")], str(tmp_path / "l.pdf"))

    def line(t, s, known=True):
        return {"text": t, "score": s, "box": (5, 5, 200, 40),
                "words": [{"text": t, "score": s, "box": (5, 5, 200, 40), "known": known,
                           "suggestion": "that" if not known else ""}]}
    h, w = cv2.imread(str(DATA / "line.png")).shape[:2]
    data = {"pages": [{"pno": 0, "dpi": 72, "turn": 0, "img_w": w, "img_h": h,
                       "lines": [line("ok", 0.99), line("thet", 0.99, False), line("blurry", 0.4)]}]}
    dlg = pdf_page.HandwritingReview(None, src, "", data)
    assert len(dlg.edits) == 2
    dlg.only.setChecked(False)                             # show all, then only the doubtful ones again
    assert len(dlg.edits) == 3
    dlg.only.setChecked(True)
    assert len(dlg.edits) == 2 and hw.stats(dlg.result_data()) == (3, 2)
    e = dlg.edits[(0, 1)]
    pdf_page.HandwritingReview.apply_fixes(e, [("thet", "that")])
    assert dlg.oks[(0, 1)].isChecked()                     # editing ticks "Correct"
    res = dlg.result_data()
    assert res["pages"][0]["lines"][1]["text"] == "that" and hw.stats(res) == (3, 1)
    assert "_was_doubtful" not in res["pages"][0]["lines"][1]
    dlg.reject()
