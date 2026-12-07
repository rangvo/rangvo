"""Phase 75: OCR's Auto engine (Tesseract first, PaddleOCR for pages it reads badly – a phone photo of a page), the
long-line fix for the PaddleOCR reader, words in the invisible text layer kept apart, lines of a slanted page kept
apart, and Copy text from the screen (reading a picture, doubtful words with suggestions, the box dragged over the
screens, the dialog)."""
import os

import cv2
import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw, ImageFont

from udp import handwriting as hw
from udp import ocr, ppocr
from udp.tools import resource_path

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)

needs_pp = pytest.mark.skipif(not hw.available(), reason="rapidocr / onnxruntime not installed")
TEXT = ("The quarterly report shows that revenue increased by 14 percent compared with last year, while operating "
        "costs fell slightly. Customers in Kolkata, Delhi and Mumbai placed 2,384 orders in March; the average "
        "delivery time was 3.6 days. Please sign the attached form and return it before 15 April 2026. Invoice No. "
        "INV-0042 / Ref: 7781-B. Contact: support@example.com, +91 98300 12345.")
LONG = "Invoice No. INV-0042 / Ref: 7781-B. Contact: support@example.com, +91 98300 12345."


def _font(size):
    return ImageFont.truetype(str(resource_path("assets/fonts/Inter-Regular.ttf")), size)


def _page(text=TEXT, size=34, width=2000) -> Image.Image:
    f = _font(size)
    img = Image.new("L", (width, 1200), 255)
    d = ImageDraw.Draw(img)
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) > width - 160:
            lines.append(cur)
            cur = w
        else:
            cur = t
    lines.append(cur)
    for i, ln in enumerate(lines):
        d.text((80, 80 + i * int(size * 1.6)), ln, font=f, fill=0)
    return img.crop((0, 0, width, 100 + len(lines) * int(size * 1.6) + 200))


def _phone(img: Image.Image) -> Image.Image:
    """A phone photo of the page: tilted, shaded from one side, a little noise and blur, smaller."""
    rng = np.random.default_rng(3)
    a = np.array(img).astype(np.float32)
    h, w = a.shape
    a = cv2.warpAffine(a, cv2.getRotationMatrix2D((w / 2, h / 2), 3.5, 1.0), (w, h), borderValue=255)
    a = a * np.tile(np.linspace(1.0, 0.55, w), (h, 1)) + rng.normal(0, 10, a.shape)
    a = cv2.resize(cv2.GaussianBlur(a, (0, 0), 1.3), (w * 2 // 3, h * 2 // 3))
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def _words_right(ref: str, got: str) -> float:
    have = set(got.split())
    ref_w = ref.split()
    return sum(w in have for w in ref_w) / len(ref_w)


# ------------------------------------------------------------------ the quality measure
def test_quality_counts_real_words_not_codes_or_junk():
    pytest.importorskip("spellchecker")
    clean = TEXT.split()
    assert ocr.quality(clean, ["eng"]) > 0.95                         # names, codes, e-mail: not held against it
    junk = ["oo", "|", "=>", "Fhe", "quarterly", "reportshows", "thatrevenueincreased", "by", "14", "a", "x"]
    assert ocr.quality(junk, ["eng"]) < 0.6
    assert ocr.quality(["INV-0042", "+91", "support@example.com", "UK"], ["eng"]) == 0.0   # (nothing to judge)
    assert ppocr.covers(["eng", "fra"]) and not ppocr.covers(["eng", "hin"]) and not ppocr.covers(["ben"])


# ------------------------------------------------------------------ the long-line fix
def test_cuts_fall_between_words():
    img = np.array(_page(LONG, size=34, width=2600).convert("RGB"))
    ink_cols = (cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)[60:140] < 128).any(axis=0)
    band = img[70:125, 60:2500]
    xs = ppocr.cuts(band)
    assert xs and all(not ink_cols[60 + x] for x in xs)               # never through a letter
    assert ppocr.cuts(band[:, :500]) == []                             # a short line isn't cut


@needs_pp
def test_a_long_line_is_read_right():
    img = cv2.cvtColor(np.array(_page(LONG, width=2200).convert("RGB")), cv2.COLOR_RGB2BGR)
    lines, _turn = ppocr.read(img, spell=False)
    text = " ".join(ln.text for ln in lines)
    assert _words_right(LONG, text) >= 0.9, text                       # (before: "1v 0 + dss :0 - . / 0 0. 005.")
    words = [w for ln in lines for w in ln.words]
    assert len(words) >= 8 and all(w.box[2] > w.box[0] for w in words)
    xs = [w.box[0] for w in words]
    assert xs == sorted(xs)                                            # each word where it is on the line


def test_lines_of_a_slanted_page_stay_apart():
    a = hw.Line("first line of the page", 0.9, (10, 10, 1300, 120), [])
    b = hw.Line("second line of the page", 0.9, (12, 55, 1310, 170), [])   # (tall upright boxes, overlapping)
    c = hw.Line("Total:", 0.9, (10, 300, 120, 340), [])
    d = hw.Line("1,250", 0.9, (900, 302, 1000, 338), [])                     # (one row, side by side)
    out = hw._reading_order([b, a, d, c])
    assert [ln.text for ln in out] == ["first line of the page", "second line of the page", "Total: 1,250"]


# ------------------------------------------------------------------ Auto
@needs_pp
def test_auto_reads_a_phone_photo_with_paddleocr_and_keeps_tesseract_for_clean_scans(tmp_path, monkeypatch):
    photo = tmp_path / "photo.png"
    _phone(_page()).convert("RGB").save(photo)
    clean = tmp_path / "clean.png"
    _page().convert("RGB").save(clean)
    for name in ("tesseract", "auto"):
        out = str(tmp_path / f"photo_{name}.pdf")
        ocr.ocr_pdf(str(photo), out, ["eng"], engine=name)
        got = fitz.open(out)[0].get_text()
        if name == "tesseract":
            tess = _words_right(TEXT, got)
        else:
            auto = _words_right(TEXT, got)
    assert auto >= 0.95 and auto > tess + 0.15, (tess, auto)          # measured: 58 % → 100 %
    assert "INV-0042" in got and "reportshows" not in got.replace(" ", " ")    # words kept apart in the layer
    called = []
    real = ocr._pp_page
    monkeypatch.setattr(ocr, "_pp_page", lambda *a, **k: called.append(1) or real(*a, **k))
    out = str(tmp_path / "clean_auto.pdf")
    ocr.ocr_pdf(str(clean), out, ["eng"], engine="auto")
    assert not called and _words_right(TEXT, fitz.open(out)[0].get_text()) >= 0.98   # the quick way kept
    text = ocr.ocr_text(str(photo), ["eng"], engine="auto")
    assert _words_right(TEXT, text) >= 0.95
    docx = ocr.ocr_to_docx(str(photo), str(tmp_path / "photo.docx"), ["eng"], engine="auto")
    from docx import Document
    words = " ".join(p.text for p in Document(docx).paragraphs)
    assert _words_right(TEXT, words) >= 0.95


def test_auto_leaves_indian_languages_to_tesseract(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "_pp_page", lambda *a, **k: pytest.fail("PaddleOCR can't read Hindi here"))
    assert not ocr._use_pp("auto", ["eng", "hin"]) and not ocr._use_pp("auto", ["ben"])
    assert not ocr._use_pp("tesseract", ["eng"])


# ------------------------------------------------------------------ a picture's text (Copy text from the screen)
def _shot(lines, size=15):
    f = _font(size)
    img = Image.new("RGB", (620, 30 + 26 * len(lines)), (250, 250, 250))
    d = ImageDraw.Draw(img)
    for i, t in enumerate(lines):
        d.text((10, 10 + 26 * i), t, font=f, fill=(25, 25, 25))
    return np.array(img)


def test_read_image_marks_doubtful_words_with_a_suggestion():
    pytest.importorskip("spellchecker")
    r = ocr.read_image(_shot(["The meeting is on Tuesday at 10:30 in room 4B.",
                              "Please bring the recieved invoices from C:\\Users\\Docs\\report.pdf"]), ["eng"],
                       "tesseract")
    assert "meeting" in r["text"] and "recieved" in r["text"] and r["engine"] == "tesseract"
    flagged = {w["text"].strip("()."): w["suggestion"] for ln in r["lines"] for w in ln["words"]
               if not w["known"]}
    assert flagged.get("recieved") == "received"                      # a quick correction is offered
    assert not any("Users" in k or k == "pdf" for k in flagged)        # paths and short words aren't judged
    assert r["doubtful"] >= 1


@needs_pp
def test_read_image_with_paddleocr():
    r = ocr.read_image(_shot(["Invoice No. INV-0042 / Ref: 7781-B.", "Total due: 12,500 rupees"]), ["eng"], "paddle")
    assert r["engine"] == "paddle" and "Total due" in r["text"]
    assert "INV-0042" in r["text"].replace(" ", "")                  # (small screen text: a space may slip in)


# ------------------------------------------------------------------ the screen: box, dialog, entry points
def test_the_box_and_the_dialog(app, monkeypatch):  # noqa: F811
    pytest.importorskip("spellchecker")
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication

    from udp import config
    from udp.gui import screen_text as st
    rgb = _shot(["Please bring the recieved invoices."], 30)
    h, w = rgb.shape[:2]
    big = QImage(rgb.tobytes(), w, h, 3 * w, QImage.Format_RGB888).copy()
    pm = QPixmap(w * 2, h * 2)                                        # a high-dpi screen: 2 real pixels per point
    pm.fill(QColor("white"))
    p = QPainter(pm)
    p.drawImage(QRect(0, 0, w * 2, h * 2), big)
    p.end()
    shots = [(QRect(100, 50, w, h), pm)]
    img = st.crop(shots, QRect(100, 50, w // 2, h))
    assert img.width() == w and img.height() == h * 2                 # cut from the real pixels
    ov = st.SnipOverlay(shots)
    got = []
    ov.chosen.connect(got.append)
    ov.show()
    ov.start, ov.end = QPoint(110, 55), QPoint(400, 90)

    class E:
        def button(self):
            return Qt.LeftButton

        def globalPosition(self):
            from PySide6.QtCore import QPointF
            return QPointF(400, 90)
    ov.mouseReleaseEvent(E())
    assert got and got[0] == QRect(QPoint(110, 55), QPoint(400, 90)).normalized()
    s = config.Settings()
    s.ocr_engine = "tesseract"
    d = st.ScreenTextDialog(st.crop(shots, QRect(100, 50, w, h)), s)
    d.show()
    d.read()
    for _ in range(300):
        pump(app, 0.05)
        if d.result:
            break
    assert "recieved" in d.text.toPlainText() and QApplication.clipboard().text() == d.text.toPlainText()
    assert d.suggestion_for("recieved") == "received" and "1 to check" in d.status.text()   # (Phase 96 wording)
    doc = d.text.document()
    cur = doc.find("recieved")
    d.replace_word(cur, "received")
    assert "received invoices" in d.text.toPlainText() and "received" in QApplication.clipboard().text()
    d.close()


def test_entry_points(app, tmp_path):  # noqa: F811
    from udp import app_keys, config
    assert any(a[0] == "app.screen_text" and a[3] == ["Ctrl+Alt+T"] for a in app_keys.ACTIONS)
    from udp.gui.settings_dialog import SettingsDialog
    sd = SettingsDialog(config.Settings())
    assert sd.screen_key.isChecked()
    sd.close()
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    s = config.Settings()
    s.download_dir = str(tmp_path)
    db = Database(str(tmp_path / "x.db"))
    win = MainWindow(DownloadManager(s, db), ConverterQueue(s, db), Bridge())
    texts = [a.text() for a in win.tray.contextMenu().actions()]
    assert "Copy text from the screen…" in texts
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(s)
    tool = page.show_tool("ocr")
    page.show()
    pump(app, 0.2)
    assert tool.engine.currentData() == "auto" and tool.engine.isVisible() and tool.snip_b.isVisible()
    tool.writing.setCurrentIndex(tool.writing.findData("handwriting"))
    assert not tool.engine.isVisible()
    page.close()
    win._quitting = True
    db.close()
