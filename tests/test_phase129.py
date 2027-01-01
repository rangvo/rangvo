"""Phase 129 – read any page: the lines of a scan are found first (borders, pictures and stamps stay a picture), the
language is found by itself, and lines standing close together are changed without harming each other."""
import os
import time

import cv2
import numpy as np
import pymupdf as fitz
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from udp import ocr
from udp import pdf_edit as pe
from udp import scan_edit as se
from udp import text_areas as ta

from .test_phase34 import app, pump  # noqa: F401
from .test_phase80 import page  # noqa: F401

FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "fonts")
EN = ["The annual function of our school will start on Sunday morning.",
      "All students are requested to be present on time for the event.",
      "Separate seats have been arranged for the parents and guests."]
BN = ["আমাদের বিদ্যালয়ের বার্ষিক অনুষ্ঠান আগামী রবিবার সকালে শুরু হবে।",
      "সকল ছাত্র ও ছাত্রীদের সময়মতো উপস্থিত থাকতে অনুরোধ করা হচ্ছে।",
      "অনুষ্ঠান শেষে সবাইকে মিষ্টি দেওয়া হবে।"]


def _has(*codes):
    dirs = [*ocr.SYSTEM_TESSDATA, os.environ.get("TESSDATA_PREFIX", "-"),
            os.path.join(os.environ.get("LOCALAPPDATA", "-"), "UniversalDownloaderPro", "tessdata")]
    return all(any(os.path.exists(os.path.join(d, f"{c}.traineddata")) for d in dirs) for c in codes)


needs_eng = pytest.mark.skipif(not (ta.model_path() and _has("eng")), reason="no line detector / English file here")
needs_ben = pytest.mark.skipif(not (ta.model_path() and _has("eng", "ben")), reason="no line detector / Bengali file")


@pytest.fixture(autouse=True)
def _languages_here(monkeypatch):
    """The language files the owner already has are used (copied into the tests' own folder), nothing is downloaded."""
    mine = os.path.join(os.environ.get("LOCALAPPDATA", ""), "UniversalDownloaderPro", "tessdata")
    if os.path.isdir(mine):
        monkeypatch.setattr(ocr, "SYSTEM_TESSDATA", [*ocr.SYSTEM_TESSDATA, mine])
    monkeypatch.setattr(ocr, "_fetch_dictionary", lambda code: None)

    def no(*_a, **_k):
        raise AssertionError("downloaded without being asked")
    monkeypatch.setattr(ocr, "download_language", no)


def _write(p, y, text, size=14, color="#111111"):
    css = "@font-face{font-family:nb;src:url(NotoSansBengali.ttf);}"
    fam = "nb" if any(ord(c) > 0x900 for c in text) else "sans-serif"
    p.insert_htmlbox(fitz.Rect(72, y, 540, y + size * 2.2),
                     f'<p style="font-family:{fam};font-size:{size}px;color:{color};margin:0">{text}</p>', css=css,
                     archive=fitz.Archive(FONTS))


def _scan(path, lines, step=30, border=False, draw=None, dpi=200):
    """A page as a scanner gives it: one JPEG picture. `border`: ornaments round the page, a photo and a turned stamp."""
    d = fitz.open()
    p = d.new_page(width=596, height=842)
    p.draw_rect(p.rect, color=None, fill=(0.97, 0.96, 0.92))
    if border:
        for k in (18, 26, 40):
            p.draw_rect(p.rect + (k, k, -k, -k), color=(0.4, 0.1, 0.2), width=2.5)
        for i in range(98):
            for x in (33, 563):
                p.draw_circle((x, 36 + i * 7.9), 2.2, color=(0.1, 0.1, 0.6), fill=(0.8, 0.3, 0.3))
        rs = np.random.RandomState(3)
        a = cv2.GaussianBlur((rs.rand(200, 260, 3) * 255).astype(np.uint8), (0, 0), 3)
        for _ in range(40):
            cv2.ellipse(a, (int(rs.randint(260)), int(rs.randint(200))), (int(rs.randint(5, 40)), int(rs.randint(3, 30))),
                        int(rs.randint(180)), 0, 360, [int(v) for v in rs.randint(0, 255, 3)], 2)
        p.insert_image(fitz.Rect(330, 560, 520, 706), stream=cv2.imencode(".png", a)[1].tobytes())
    if draw:
        draw(p)
    for i, t in enumerate(lines):
        _write(p, 120 + i * step, t)
    pix = p.get_pixmap(dpi=dpi, alpha=False)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()
    if border:
        k = dpi / 72
        lay = np.zeros(img.shape[:2], np.uint8)
        at = (int(150 * k), int(690 * k))
        cv2.putText(lay, "APPROVED 2026", (at[0] - int(46 * k), at[1]), cv2.FONT_HERSHEY_DUPLEX, 0.45 * k, 255, 2, cv2.LINE_AA)
        lay = cv2.warpAffine(lay, cv2.getRotationMatrix2D(at, 14, 1), lay.shape[::-1])
        img[lay > 90] = (170, 30, 40)
    out = fitz.open()
    q = out.new_page(width=596, height=842)
    q.insert_image(q.rect, stream=cv2.imencode(".jpg", img[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes())
    out.save(str(path))
    return str(path)


def _texts(res):
    return [" ".join(w["t"] for w in ln["words"]) for ln in res["lines"]]


def _shot(doc, rect, dpi=150):
    pix = doc[0].get_pixmap(clip=rect, dpi=dpi, colorspace=fitz.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).astype(int)


# ------------------------------------------------------------------ parts that need no reader
def test_a_border_read_as_letters_is_told_from_text():
    assert ta.is_ornament("RAAAAAAAAAAAAAAAAAAAGAC") and ta.is_ornament("20.0.0.0.0.0.0,0.0.0.0,0,0")
    for t in ("....................", "DADA/BXUTI-GERI/THUNDER-2026/01", "1,000,000", "a" * 12,
              "internationalisation-of-software"):
        assert not ta.is_ornament(t), t


def test_joined_words_are_cut_where_a_word_can_begin():
    assert ta.cut_at("আমিবাজারে", "আমি", "বাজারে", 0.35) == 3
    assert ta.cut_at("আমিবাজারে", "আমি", "বাজরে", 0.35) == 3               # (a half read a little differently)
    assert ta.cut_at("আমিবাজারে", "xyz", "qrs", 0.35) is None               # (halves that aren't this word)
    assert not ta._starts("আমি", 2)                                          # never on a vowel sign
    assert ta.cut_near("আমিবাজারে", 0.35) == 3                                # (the halves gave nothing: by the gap)
    assert ta.cut_near("আমিচরম", 0.5, {"আমি", "চরম"}.__contains__) == 3


def test_the_page_with_only_its_lines_keeps_their_pixels():
    rgb = np.random.RandomState(1).randint(60, 200, (400, 600, 3), np.uint8)
    rgb[100:140, 100:400] = 245
    rgb[110:130, 120:380:7] = 20
    out = ta.only_text(rgb, [(100, 100, 400, 140)])
    assert (out[100:140, 100:400] == rgb[100:140, 100:400]).all()
    assert out[300:].std() < 3 and out[300:].mean() > 200                      # the rest: plain paper
    assert not ta.is_plain(rgb, [(100, 100, 400, 140)])


# ------------------------------------------------------------------ reading
@needs_eng
def test_border_picture_and_stamp_stay_a_picture(tmp_path):
    res = se.recognise(_scan(tmp_path / "a.pdf", EN, border=True), languages=["auto"])
    assert _texts(res) == EN and res["languages"] == ["eng"] and res["left"] >= 1


@needs_eng
def test_the_cells_of_a_small_table(tmp_path):
    def table(p):
        for r in range(6):
            for c in range(3):
                x, y = 80 + c * 150, 300 + r * 26
                p.draw_rect(fitz.Rect(x, y, x + 150, y + 26), color=(0.2, 0.2, 0.2), width=0.8)
                p.insert_text((x + 8, y + 17), ("paid", f"{(r + 3) * 125}.00", f"Item {r + 1}")[c], fontsize=12)
    got = _texts(se.recognise(_scan(tmp_path / "t.pdf", [], draw=table)))
    assert len(got) == 18 and got.count("paid") == 6 and "Item 6" in got and "1000.00" in got


@needs_ben
def test_the_language_is_found_by_itself(tmp_path):
    res = se.recognise(_scan(tmp_path / "b.pdf", BN + EN, border=True), languages=["auto"])
    got = _texts(res)
    assert res["languages"] == ["eng", "ben"] and len(got) == 6 and got[3:] == EN
    words = " ".join(BN).split()
    assert sum(w in " ".join(got[:3]).split() for w in words) >= 0.85 * len(words), got
    sizes = [ln["size"] for ln in res["lines"]]
    assert max(sizes) <= 1.3 * min(sizes), sizes                              # (Bengali lines came out 1.5–3 × too big)
    for ln in res["lines"]:
        assert ln["rect"][3] - ln["rect"][1] < 1.6 * ln["size"]


@needs_eng
def test_a_language_that_is_not_here_is_asked_for_never_downloaded(tmp_path, monkeypatch):
    src = _scan(tmp_path / "b.pdf", BN)
    monkeypatch.setattr(ocr, "installed_languages", lambda: {"eng"})
    res = se.recognise(src, languages=["auto"])
    assert res["need"] == ["ben", "hin"] and res["lines"] == []
    assert not se.recognise(_scan(tmp_path / "e.pdf", EN, border=True), languages=["auto"]).get("need")


def test_a_page_is_cut_between_its_lines_only():
    boxes = [(0, y, 400, y + 20) for y in range(0, 300, 30)]
    parts = se._split(boxes, 4)
    assert [i for a, b in parts for i in range(a, b)] == list(range(10)) and len(parts) == 4
    beside = [(x, y, x + 180, y + 20) for y in range(0, 90, 30) for x in (0, 200)]
    for a, b in se._split(beside, 3)[1:]:
        assert beside[a][1] > beside[a - 1][1]                                # (never between two cells of a row)


@needs_eng
def test_a_page_read_in_parts_is_the_same_page(tmp_path, monkeypatch):
    src = _scan(tmp_path / "a.pdf", EN * 4, border=True)
    monkeypatch.setattr(se, "HELPERS", 3)
    assert _texts(se.recognise(src, languages=["eng"])) == EN * 4
    assert [f for f in os.listdir(tmp_path) if "part" in f] == []             # (nothing left behind)


@needs_ben
def test_an_english_word_in_a_bengali_line_stays_english(tmp_path):
    line = "আমাদের বিদ্যালয়ের অনুষ্ঠান Department of School সকালে শুরু হবে।"
    got = _texts(se.recognise(_scan(tmp_path / "m.pdf", [line, BN[1], EN[0]]), languages=["eng", "ben"]))
    assert "Department of School" in got[0] and got[2] == EN[0]


@needs_eng
def test_without_the_detector_the_page_is_read_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(ta, "_session", None)
    monkeypatch.setattr(ta, "model_path", lambda: "")
    assert _texts(se.recognise(_scan(tmp_path / "a.pdf", EN))) == EN


@needs_eng
def test_a_line_the_reader_drops_is_read_by_itself(tmp_path, monkeypatch):
    real, calls = se._ocr_words, []

    def drops(rgb, lang, tess):
        got = real(rgb, lang, tess)
        calls.append(rgb.shape)
        if len(calls) > 1:
            return got
        lost = next((w[5], w[6]) for w in got if w[4] == "requested")
        return [w for w in got if (w[5], w[6]) != lost]
    monkeypatch.setattr(se, "_ocr_words", drops)
    assert _texts(se.recognise(_scan(tmp_path / "a.pdf", EN))) == EN and len(calls) >= 2


# ------------------------------------------------------------------ changing the lines
@needs_eng
def test_light_letters_on_a_dark_band_are_read_and_changed(tmp_path):
    def band(p):
        p.draw_rect(fitz.Rect(0, 60, 596, 110), color=None, fill=(0.1, 0.15, 0.35))
        _write(p, 72, "School Report 2026", 20, "#ffffff")
    src = _scan(tmp_path / "a.pdf", EN, draw=band)
    d = fitz.open(src)
    se.add_lines(d, 0, se.recognise(src))
    b = next(b for b in pe.text_blocks(d, 0) if b.text == "School Report 2026")
    assert b.color > "#d0"
    where = fitz.Rect(b.rect[2] - 45, b.rect[1], b.rect[2] + 5, b.rect[3])
    before = _shot(d, where)
    pe.replace_text(d, b, "School Report 1999")
    after = _shot(d, where)
    assert (after > 190).sum() > 0.6 * (before > 190).sum()                    # light letters again …
    assert np.median(after) < 90 and np.abs(after - before).max() > 100        # … on the same dark band


@needs_ben
def test_lines_close_together_are_changed_without_harming_each_other(tmp_path):
    src = _scan(tmp_path / "a.pdf", [BN[0], BN[1], BN[0]], step=18)
    d = fitz.open(src)
    assert se.add_lines(d, 0, se.recognise(src, languages=["eng", "ben"])) == 3
    a, b, c = pe.text_blocks(d, 0)
    old = b.text.split()[1]
    pe.replace_text(d, b, b.text.replace(old, "শিশু", 1))
    typed = fitz.Rect(b.rect)
    ink = (_shot(d, typed) < 128).sum()
    top = _shot(d, fitz.Rect(a.rect) + (0, 0, 0, -4))
    pe.replace_text(d, c, c.text.replace(c.text.split()[0], "তোমাদের", 1))
    assert "শিশু" in " ".join(x.text for x in pe.text_blocks(d, 0))
    assert abs(int((_shot(d, typed + (0, 0, 0, -4)) < 128).sum()) - ink) < 0.25 * ink   # the typed word is still there
    assert np.abs(_shot(d, fitz.Rect(a.rect) + (0, 0, 0, -4)) - top).max() <= 40


# ------------------------------------------------------------------ in the editor
def _wait(app, ed, secs=120):  # noqa: F811
    end = time.time() + secs
    pump(app, 0.1)
    while ed._scan_busy and time.time() < end:
        pump(app, 0.05)
    pump(app, 0.2)


@needs_eng
def test_a_double_click_on_an_unread_scan_reads_it_and_opens_the_line(app, page, tmp_path):  # noqa: F811
    ed = page.show_tool("edit")
    ed.open_path(_scan(tmp_path / "a.pdf", EN, border=True))
    pump(app, 0.3)
    assert "found by itself" in ed.scan_msg.text()
    c = ed.view.canvas
    q = QPointF(c.disp(fitz.Rect(100, 152, 300, 166)).center())
    for kind, held in ((QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton),
                       (QEvent.MouseButtonDblClick, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton)):
        QApplication.sendEvent(c, QMouseEvent(kind, q, QPointF(c.mapToGlobal(q.toPoint())), Qt.LeftButton, held,
                                              Qt.NoModifier))
    assert ed._scan_busy
    _wait(app, ed)
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.text == EN[1], ed.result.msg.text()
    assert ed.inline.isVisible() and not ed.inline.box_mode
    msg = ed.result.msg.text()
    assert "Found 3 line(s)" in msg and "English" in msg and "stays a picture" in msg
    se.save_lines(ed.session.doc, 0, [])                       # "Read again": the list shows the new reading
    ed._fill_objects()
    assert len([o for o in ed._objs if isinstance(o, pe.TextBlock)]) == 0
    ed._read_scan(None)
    _wait(app, ed)
    assert [o.text for o in ed._objs if isinstance(o, pe.TextBlock)] == EN
    ed.session.dirty = False


def test_the_editor_asks_before_a_language_is_downloaded(app, page, tmp_path, monkeypatch):  # noqa: F811
    from udp import pdf_jobs
    ed = page.show_tool("edit")
    ed.open_path(_scan(tmp_path / "a.pdf", EN))
    pump(app, 0.3)
    runs, got, answers = [], [], [[], ["ben"]]
    line = {"rect": [72, 120, 300, 136], "base": 133.0, "top": 121.0, "bottom": 136.0, "size": 14.0, "font": "Arial",
            "serif": False, "mono": False, "ink": "#111111", "paper": "#f7f5eb", "gap": 4.0, "align": "left",
            "words": [{"t": "words", "x": [72, 300], "b": 0, "k": "img"}]}

    def run(_job, languages=None, hint=None, **_k):
        runs.append(languages)
        if languages == ["auto"] and "ben" not in got:
            return {"lines": [], "need": ["ben", "hin"], "languages": ["eng"], "left": 0}
        return {"lines": [dict(line)], "languages": ["eng"], "left": 0, "rot": 0, "area": [0, 0, 596, 842]}
    monkeypatch.setattr(pdf_jobs, "run", run)
    monkeypatch.setattr(ed, "_ask_language", lambda need: answers.pop(0))
    monkeypatch.setattr(ocr, "download_language", lambda c, *a, **k: got.append(c))
    ed._read_scan(None)                                        # "Not now": read in what is here, nothing downloaded
    _wait(app, ed)
    assert runs == [["auto"], ["eng"]] and got == []
    runs.clear()
    ed._read_scan(None)                                        # "Bengali": downloaded, then read again
    _wait(app, ed)
    _wait(app, ed)
    assert got == ["ben"] and runs == [["auto"], ["auto"]] and "Found 1 line" in ed.result.msg.text()
    ed.session.dirty = False
