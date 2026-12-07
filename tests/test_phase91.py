"""Phase 91 – PDF & Reader that understand: crooked, sideways and upside-down scans read set straight (the text sits
on the words, or the pages themselves set straight); the Reader selects words (drag), copies (Ctrl+C), highlights
and underlines a selection, follows links, and offers to make a scanned book's text selectable."""
import os
import time

import numpy as np
import pymupdf as fitz
import pytest

from udp import ocr

needs_tess = pytest.mark.skipif(not ocr.installed_languages() or "eng" not in ocr.installed_languages(),
                                reason="needs Tesseract's English")
TEXT = ("The quick brown fox jumps over the lazy dog. Rangvo reads crooked pages now. "
        "Every scanned book deserves text you can select, copy and search. ") * 5


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def wait(app, cond, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.03)
    return cond()


def _scan(tmp_path, turn: str = "", lean: float = 0.0, name: str = "scan.pdf") -> str:
    """A one-page scan: the text drawn, made a picture, leant / turned, put in a PDF as an image only."""
    import cv2
    d = fitz.open()
    p = d.new_page(width=595, height=842)
    p.insert_textbox(fitz.Rect(60, 80, 535, 780), TEXT, fontsize=14, fontname="helv")
    pix = p.get_pixmap(dpi=150)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[..., :3].copy()
    h, w = img.shape[:2]
    if lean:
        img = cv2.warpAffine(img, cv2.getRotationMatrix2D((w / 2, h / 2), lean, 1.0), (w, h),
                             borderValue=(255, 255, 255))
    if turn == "180":
        img = cv2.rotate(img, cv2.ROTATE_180)
    elif turn == "90":
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    ok, png = cv2.imencode(".png", img)
    out = fitz.open()
    ih, iw = img.shape[:2]
    pg = out.new_page(width=iw * 72 / 150, height=ih * 72 / 150)
    pg.insert_image(pg.rect, stream=png.tobytes())
    path = str(tmp_path / name)
    out.save(path)
    return path


def _on_the_words(page, word="crooked") -> bool:
    """The found word's box covers dark ink in the page's picture (the text sits on the words)."""
    hits = page.search_for(word)
    if not hits:
        return False
    pix = page.get_pixmap(dpi=72)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[..., 0]
    inked = 0
    for r in hits:
        r = r * page.rotation_matrix if page.rotation else r
        r = fitz.Rect(r).normalize() & fitz.Rect(0, 0, pix.width, pix.height)
        box = img[int(r.y0):int(r.y1) + 1, int(r.x0):int(r.x1) + 1]
        inked += box.size and (box < 128).mean() > 0.08
    return inked >= len(hits) * 0.8


# ------------------------------------------------------------------ crooked scans
@needs_tess
@pytest.mark.parametrize("turn,lean", [("", -4.0), ("180", 0.0), ("90", 0.0)])
def test_crooked_and_turned_scans_are_read_and_the_text_sits_on_the_words(tmp_path, turn, lean):
    src = _scan(tmp_path, turn, lean)
    out, n = ocr.ocr_pdf(src, str(tmp_path / "out.pdf"), ["eng"])
    page = fitz.open(out)[0]
    assert n == 1 and len(page.search_for("crooked")) >= 4
    assert page.rotation == 0                                           # (the look is kept as it was)
    assert _on_the_words(page)


@needs_tess
def test_the_pages_themselves_can_be_set_straight(tmp_path):
    lean = fitz.open(ocr.ocr_pdf(_scan(tmp_path, "", -4.0, "a.pdf"), str(tmp_path / "a_s.pdf"), ["eng"],
                                 straighten=True)[0])[0]
    side = fitz.open(ocr.ocr_pdf(_scan(tmp_path, "90", 0.0, "b.pdf"), str(tmp_path / "b_s.pdf"), ["eng"],
                                 straighten=True)[0])[0]
    upside = fitz.open(ocr.ocr_pdf(_scan(tmp_path, "180", 0.0, "c.pdf"), str(tmp_path / "c_s.pdf"), ["eng"],
                                   straighten=True)[0])[0]
    assert side.rotation == 270 and upside.rotation == 180              # (turned pages: by their page turn)
    for pg in (lean, side, upside):
        words = pg.get_text("words")
        assert len(pg.search_for("crooked")) >= 4
        ys = [w[1] for w in words if w[4] == "The"]                     # (a leaning page: its lines level now)
        assert ys
    lines = {}
    for w in lean.get_text("words"):
        lines.setdefault((w[5], w[6]), []).append(w[1])
    spread = max(max(v) - min(v) for v in lines.values() if len(v) > 4)
    assert spread < 6                                                   # (each line straight across)


def test_straightened_leaves_a_straight_page_alone():
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 100), "A straight line of text, nothing leaning here.", fontsize=14)
    pix = p.get_pixmap(dpi=100)
    same, lean = ocr.straightened(pix)
    assert lean == 0.0 and same is pix


# ------------------------------------------------------------------ the Reader
def _text_pdf(tmp_path) -> str:
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 100), "Rangvo lets you select these words easily.", fontsize=14)
    p.insert_text((72, 130), "Second line here for copying across lines.", fontsize=14)
    d.new_page().insert_text((72, 100), "Page two.", fontsize=14)
    p = d[0]
    p.insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(72, 300, 200, 320), "page": 1})
    p.insert_text((72, 315), "Go to page two", fontsize=12)
    path = str(tmp_path / "words.pdf")
    d.save(path)
    return path


@pytest.fixture()
def reader(app, settings, tmp_path):
    from udp.gui.library_page import ReaderView
    from udp.library import Library
    lib = Library(tmp_path / "lib.db")
    r = ReaderView(lib, settings)
    r.resize(1000, 800)
    r.show()
    r._lib_ = lib
    yield r
    r.dirty = False
    r.close()


def _drag(app, canvas, a, b):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    QTest.mousePress(canvas, Qt.LeftButton, Qt.NoModifier, QPoint(*a))
    for k in range(1, 6):
        QTest.mouseMove(canvas, QPoint(int(a[0] + (b[0] - a[0]) * k / 5), int(a[1] + (b[1] - a[1]) * k / 5)))
    QTest.mouseRelease(canvas, Qt.LeftButton, Qt.NoModifier, QPoint(*b))
    app.processEvents()


def _at(canvas, page, x, y):
    r = canvas.to_widget(page, fitz.Rect(x, y, x + 1, y + 1))
    return r.x(), r.y()


def test_the_reader_selects_copies_and_highlights(app, reader, tmp_path):
    from PySide6.QtGui import QGuiApplication
    from udp.gui.library_page import ReaderView  # noqa: F401
    r = reader
    assert r.open_book(r._lib_.add(_text_pdf(tmp_path)))
    r.mode_box.setCurrentIndex(r.mode_box.findData("single")) if r.mode_box.findData("single") >= 0 else None
    wait(app, lambda: bool(r.canvas.slots), 5)
    c = r.canvas
    shown = []
    r.selection_menu = lambda where: shown.append(where)               # (the menu: just noted)
    _drag(app, c, _at(c, 0, 74, 95), _at(c, 0, 200, 126))
    assert c.sel is not None
    text = c.selected_text()
    assert text.startswith("Rangvo lets you select") and "\nSecond line here" in text
    assert shown                                                       # (the menu comes up on release)
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    QTest.keyClick(c, Qt.Key_C, Qt.ControlModifier)
    assert QGuiApplication.clipboard().text() == text
    del r.selection_menu
    r._mark_selection("highlight")
    pg = r.doc.doc[0]
    kinds = [a.type[1] for a in pg.annots()]
    assert kinds == ["Highlight"] and c.sel is None and r.dirty
    QTest.keyClick(c, Qt.Key_Escape)


def test_a_click_on_a_link_goes_there(app, reader, tmp_path):
    r = reader
    assert r.open_book(r._lib_.add(_text_pdf(tmp_path)))
    wait(app, lambda: bool(r.canvas.slots), 5)
    c = r.canvas
    from udp import reader_core as rc
    assert rc.link_at(r.doc, 0, 100, 310) == {"kind": "page", "page": 1}
    x, y = _at(c, 0, 100, 310)
    _drag(app, c, (x, y), (x, y))
    assert wait(app, lambda: r.page == 1, 3)


@needs_tess
def test_a_scanned_book_offers_selectable_text(app, reader, tmp_path):
    r = reader
    src = _scan(tmp_path, "", -3.0, "book scan.pdf")
    book = r._lib_.add(src)
    assert r.open_book(book)
    assert r.scan_bar.isVisible() and r.scan_go.isVisible()
    r.make_selectable()
    assert wait(app, lambda: r._scan_job is None, 120)
    assert "Done" in r.scan_l.text(), r.scan_l.text()
    assert r.book.path.endswith("book scan (selectable text).pdf") and os.path.exists(src)
    assert r.doc.doc[0].search_for("crooked")
    assert "Done" in r.scan_l.text() and r._lib_.get(book.id).path == r.book.path
    r2_words = r.canvas.words(0)
    assert any(w[4] == "crooked" for w in r2_words)


def test_word_selection_helpers():
    from udp import reader_core as rc
    words = [(0, 0, 10, 10, "a", 0, 0, 0), (12, 0, 20, 10, "b", 0, 0, 1), (0, 12, 10, 22, "c", 0, 1, 0),
             (0, 40, 10, 50, "d", 1, 0, 0)]
    got = rc.select_words(words, (1, 5), (5, 45))
    assert [w[4] for w in got] == ["a", "b", "c", "d"]
    assert rc.words_text(got) == "a b\nc\n\nd"
    assert [w[4] for w in rc.select_words(words, (15, 5), (1, 15))] == ["b", "c"]


# ------------------------------------------------------------------ spelling that understands
WORDS = {"phone": 4000000, "one": 90000000, "fine": 30000000, "number": 50000000, "my": 80000000, "the": 99000000,
         "because": 20000000, "definitely": 5000000, "defiantly": 300000, "i": 90000000, "agree": 6000000,
         "want": 30000000, "to": 99000000, "by": 60000000, "buy": 9000000, "a": 99000000, "book": 9000000,
         "their": 30000000, "there": 40000000, "is": 99000000, "problem": 8000000, "friend": 7000000,
         "fiend": 200000, "with": 70000000, "car": 6000000, "it": 90000000, "it's": 300000, "its": 20000000,
         "nice": 8000000, "day": 20000000, "met": 9000000}
PAIRS = {"my phone": 90000, "my one": 30000, "phone number": 400000, "one number": 20000, "fine number": 100,
         "to by": 1600000, "to buy": 20000000, "by a": 61000000, "buy a": 10300000, "their is": 130000,
         "there is": 70000000, "is a": 90000000, "my friend": 900000, "friend with": 200000,
         "it is": 90000000, "its nice": 90000, "is nice": 900000, "nice day": 800000, "a nice": 9000000,
         "its a": 1700000, "it a": 9000000}


@pytest.fixture()
def speller(settings):
    from udp import spelling
    d = spelling.folder()
    (d / spelling.FILES["words"][0]).write_text("﻿" + "\n".join(f"{w} {c}" for w, c in WORDS.items()),
                                                 encoding="utf-8")
    (d / spelling.FILES["pairs"][0]).write_text("\n".join(f"{p} {c}" for p, c in PAIRS.items()), encoding="utf-8")
    spelling.reload()
    yield spelling.get()
    spelling._speller = None


def test_spelling_weighs_sound_keys_and_the_sentence(speller):
    from udp import spelling as sp
    assert sp.sound("phone") == sp.sound("fone") and sp.sound("knight") == sp.sound("nite")
    assert sp.typing_distance("thw", "the") < sp.typing_distance("thx", "the")        # (w is next to e)
    assert sp.typing_distance("recieve", "receive") < 1                               # (two letters swapped)
    assert speller.suggest("fone", "my", "number")[0] == "phone"                    # (sounds alike – before "one")
    assert speller.suggest("definately", "I", "agree")[0] == "definitely"
    assert speller.suggest("Freind")[0] == "Friend" and speller.suggest("BECUASE")[0] == "BECAUSE"
    assert speller.known("it's") and not speller.known("fone")


def test_spelling_finds_real_words_wrong_in_their_sentence(speller):
    def flagged(text):
        return [(w, kind, speller.confusion(w, *speller.neighbours(text, a, b)))
                for a, b, w, kind in speller.check(text)]
    assert flagged("I want to by a book") == [("by", "sentence", "buy")]
    assert flagged("Their is a problem") == [("Their", "sentence", "There")]
    assert flagged("I want to buy a book") == [] and flagged("There is a problem") == []
    assert flagged("It's a nice day") == []                                           # (judged as "it is")
    assert flagged("my fone number") == [("fone", "spelling", None)]
    assert flagged("I met Zorblax there") == []                                       # (a name mid-sentence)


def test_spelling_learns_words_and_works_without_the_lists(settings):
    from udp import spelling
    spelling.reload()                                           # (no lists here: pyspellchecker's words)
    sp = spelling.get()
    assert not sp.full and sp.known("because") and not sp.known("becuase")
    assert sp.suggest("becuase")[0] == "because"
    sp.add_word("Rangvo")
    spelling.reload()
    assert spelling.get().known("rangvo")                       # (kept in my_words.txt)
    spelling._speller = None


def test_a_wrong_word_list_is_never_kept(settings, monkeypatch):
    import io
    from udp import spelling

    class Fake(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(spelling.urllib.request, "urlopen", lambda *a, **k: Fake(b"not the list"))
    with pytest.raises(RuntimeError, match="SHA-256"):
        spelling.download()
    assert not spelling.have_lists() and not list(spelling.folder().glob("*.part"))


def test_editors_underline_and_suggest(app, speller):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QPlainTextEdit
    from udp.gui import spell_ui
    ed = QPlainTextEdit()
    spell_ui.install(ed)
    ed.resize(500, 200)
    ed.show()
    ed.setPlainText("Call my fone number. I want to by a book")
    app.processEvents()
    fmts = ed.document().firstBlock().layout().formats()
    colours = {(f.start, f.length): f.format.underlineColor().name() for f in fmts}
    text = ed.toPlainText()
    assert colours[(text.index("fone"), 4)] == spell_ui.RED.name()
    assert colours[(text.index("by a"), 2)] == spell_ui.BLUE.name()
    cur = ed.textCursor()
    cur.setPosition(text.index("fone") + 1)
    pos = ed.cursorRect(cur).center()
    menu = ed._udp_spell_menu.build(pos)
    names = [a.text() for a in menu.actions()]
    assert names[0] == "phone" and "Add “fone” to my dictionary" in names and "Check spelling as I type" in names
    menu.actions()[0].trigger()
    assert ed.toPlainText().startswith("Call my phone number.")
    cur.setPosition(ed.toPlainText().index("by a") + 1)
    menu = ed._udp_spell_menu.build(ed.cursorRect(cur).center())
    assert menu.actions()[0].text().startswith("buy")
    menu.actions()[0].trigger()
    assert ed.toPlainText().endswith("I want to buy a book")
    ed.close()


def test_the_pdf_text_editors_check_spelling(app, settings):
    from udp.gui import pdf_page
    import inspect
    src = inspect.getsource(pdf_page)
    assert "spell_ui.install(self.inline)" in src
    assert "spell_ui.install(self.t_text)" not in src          # (Phase 100: checked on the page only, not twice)
    from udp.gui import pdf_review
    assert "getMultiLineText" not in inspect.getsource(pdf_review)


# ------------------------------------------------------------------ the natural reading voice
def test_the_reading_is_planned_like_a_reader_reads():
    from udp import reading_voice as rv
    text = ("CHAPTER ONE\n\nThe old man looked out at the sea. For a long time, after Mr. Smith had gone and the "
            "boats had come in one by one through the grey morning light, he said nothing at all, and the gulls "
            "wheeled over-\nhead without a sound.\n“Are you coming?” she asked softly. He didn't answer, not at "
            "first…\n\n12\n\nनमस्ते, आज मौसम बहुत अच्छा है। এটা বাংলা লেখা।")
    ps = rv.plan(text)
    kinds = [(p.kind, p.lang) for p in ps]
    assert ps[0].text == "CHAPTER ONE" and ps[0].kind == "heading" and ps[0].pause >= 0.8
    assert ps[1].text == "The old man looked out at the sea." and ps[1].pause == rv.PAUSE["sentence"]
    assert "Mr. Smith" in ps[2].text                                    # (not split after "Mr.")
    long_parts = [p for p in ps if "gulls" in p.text or "grey morning" in p.text]
    assert len(long_parts) == 2 and long_parts[0].pause < 0.1 and all(p.speed < 1 for p in long_parts)
    assert "overhead" in long_parts[1].text                             # (the line-end hyphen joined)
    d = next(p for p in ps if p.kind == "dialogue")
    assert d.text == "“Are you coming?”" and d.speed > 1
    trail = next(p for p in ps if p.text.startswith("He didn't"))
    assert trail.pause >= rv.PAUSE["trail"]                             # (the end of a paragraph, a trailing …)
    assert not any(p.text == "12" for p in ps)                          # (a lone page number isn't read)
    assert ("say", "hi") in kinds and ("say", "other") in kinds         # (Hindi in Kokoro, Bengali left to the PC)
    assert all(text[p.start:p.start + 5] == p.text[:5] or p.kind == "heading" for p in ps[:3])


def _sine(piece, speed):
    import numpy as np
    n = int(0.05 * 24000 * max(1, len(piece.text) // 20))
    return (0.2 * np.sin(np.arange(n) * 2 * np.pi * 220 / 24000)).astype(np.float32)


def test_the_reading_is_made_ahead_in_order_and_can_grow():
    from udp import reading_voice as rv
    ps = rv.plan("One sentence. Two sentences here. Three.")
    r = rv.Reading(ps[:1], rv.Narrator(), render=_sine, closed=False)
    got = []
    end = time.time() + 5
    while time.time() < end:
        x = r.next(timeout=0.1)
        if x == "wait":
            if len(got) == 1 and len(r.pieces) == 1:
                r.add(ps[1:])
                r.close()
            continue
        if x is None:
            break
        got.append(x[1].text)
    assert got == [p.text for p in ps] and r.speed_ratio < 1
    r2 = rv.Reading(rv.plan("A. B. C. D. E. F. G."), rv.Narrator(), render=_sine)
    r2.stop()
    assert not r2.thread.join(2) and not r2.thread.is_alive()           # (Stop ends the making at once)


class _FakeSink:
    made = []

    def __init__(self, parent):
        self.ok = True
        self.data = b""
        self.cap = 24000
        _FakeSink.made.append(self)

    def free(self):
        return self.cap

    def write(self, b):
        self.data += b
        return len(b)

    def queued(self):
        return 0.0

    def pause(self, on):
        pass

    def close(self):
        pass


def test_the_voice_player_plays_every_piece_and_tells_where_it_is(app):
    from udp import reading_voice as rv
    from udp.gui.voice_player import VoicePlayer
    pl = VoicePlayer(sink_factory=_FakeSink)
    heard, ended = [], []
    pl.piece_started.connect(lambda i, p: heard.append(p.text))
    pl.finished.connect(lambda: ended.append(1))
    n = rv.Narrator()
    n.render = _sine
    ps = rv.plan("First sentence here. Then a second one. And the last.")
    assert pl.start(ps, n)
    assert wait(app, lambda: bool(ended), 10)
    assert heard == [p.text for p in ps] and not pl.playing
    assert len(_FakeSink.made[-1].data) == 2 * sum(len(_sine(p, 1)) for p in ps)


def test_the_reader_reads_on_in_the_natural_voice_page_after_page(app, reader, tmp_path, monkeypatch):
    from udp import reading_voice as rv
    from udp.gui import voice_player
    monkeypatch.setattr(rv, "have_engine", lambda: True)
    monkeypatch.setattr(rv, "have_model", lambda: True)
    monkeypatch.setattr(rv.Narrator, "render", lambda self, p, speed=1.0: _sine(p, speed))
    monkeypatch.setattr(voice_player, "_Sink", _FakeSink)
    d = fitz.open()
    for k in range(3):
        d.new_page().insert_text((72, 100), f"This is page number {k + 1}. It has two sentences.", fontsize=14)
    path = str(tmp_path / "three.pdf")
    d.save(path)
    r = reader
    assert r.open_book(r._lib_.add(path))
    marked = []
    orig = r._piece_heard
    r._piece_heard = lambda i, p: (orig(i, p), marked.append((p.page, [w[4] for w in r.canvas.reading[1]])))
    r.voice = None
    r._voice_player()
    r.voice.piece_started.disconnect()
    r.voice.piece_started.connect(r._piece_heard)
    r.tts_b.setChecked(True)
    r._toggle_tts()
    assert wait(app, lambda: not r.tts_b.isChecked(), 15)
    assert [m[0] for m in marked] == [0, 0, 1, 1, 2, 2] and r.page == 2
    assert marked[0][1] == ["This", "is", "page", "number", "1."]          # (the words being heard, marked)


def test_choosing_the_natural_voice_offers_it_when_it_isnt_here(app, reader, tmp_path, monkeypatch):
    from udp import reading_voice as rv
    monkeypatch.setattr(rv, "have_engine", lambda: True)
    monkeypatch.setattr(rv, "have_model", lambda: False)
    r = reader
    assert r.open_book(r._lib_.add(_text_pdf(tmp_path)))
    spoken = []
    monkeypatch.setattr(r, "_system_tts", lambda: True)
    monkeypatch.setattr(r, "_speak_page", lambda: spoken.append(r.page))
    r.tts_b.setChecked(True)
    r._toggle_tts()
    assert r.voice_bar.isVisible() and r.voice_go.isVisible() and str(rv.MB) in r.voice_l.text()
    assert spoken == [0]                                               # (the PC's voice reads meanwhile)
    names = [a.text() for a in r.tts_b.menu().actions()]
    assert "Heart (US, woman)" in names and "The PC's own voice" in names
    act = next(a for a in r.tts_b.menu().actions() if a.text() == "The PC's own voice")
    act.trigger()
    assert r.s.reader_voice == "system"


@pytest.mark.skipif(not os.environ.get("UDP_KOKORO_DIR"), reason="needs the Kokoro model (UDP_KOKORO_DIR)")
def test_the_real_natural_voice_speaks(settings, monkeypatch):
    import numpy as np
    from udp import reading_voice as rv
    monkeypatch.setattr(rv, "folder", lambda: __import__("pathlib").Path(os.environ["UDP_KOKORO_DIR"]))
    assert rv.available()
    n = rv.Narrator()
    for text in ("The old man looked out at the sea.", "नमस्ते, आज मौसम बहुत अच्छा है।"):
        p = rv.plan(text)[0]
        a = n.render(p)
        speech = a[: len(a) - int(rv.RATE * p.pause)]
        assert 1.0 < len(speech) / rv.RATE < 6 and 0.02 < float(np.sqrt((speech ** 2).mean())) < 0.5


# ------------------------------------------------------------------ ask the book
def test_the_book_is_searched_for_the_question():
    from udp import doc_ask as da
    pages = ["The cat sat on the mat in Kolkata on a sunny day. " * 6,
             "Rangvo's author lives in a small town. He loves running every morning along the river Hooghly.",
             "Chapter three describes the train journey to Darjeeling, where tea gardens cover the hills."]
    ix = da.Index(pages)
    assert ix.search("Where does the author run?")[0].page == 1          # (run ~ running)
    assert ix.search("What covers the hills near Darjeeling?")[0].page == 2
    assert ix.search("quantum chromodynamics") == []
    assert da.stem("studies") == da.stem("study") and da.stem("running") == "run"
    assert da.pages_cited("He runs by the Hooghly (p. 2); tea (pp. 3–4).") == [2, 3, 4]
    found = ix.search("author running Darjeeling tea")
    p = da.prompt("Where?", da.context(found), "My book")
    assert "[page 2]" in p and "[page 3]" in p and "only the passages" in p


def _fake_ai(answer: str):
    """A stand-in for llama-server: streams `answer` word by word (as /v1/chat/completions with stream)."""
    import http.server
    import json
    import socketserver
    asked = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for w in answer.split(" "):
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": w + " "}}]}).encode()
                                 + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *a):
            pass
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, asked


def test_asking_the_book_finds_the_pages_and_the_ai_answers_from_them(app, reader, tmp_path, monkeypatch):
    from udp import vlm
    d = fitz.open()
    for text in ("The cat sat on the mat in Kolkata.", "The author loves running along the river Hooghly every "
                 "morning before work.", "Tea gardens cover the hills of Darjeeling."):
        d.new_page().insert_text((72, 100), text, fontsize=11)
    path = str(tmp_path / "ask.pdf")
    d.save(path)
    r = reader
    assert r.open_book(r._lib_.add(path))
    srv, asked = _fake_ai("He runs along the Hooghly (p. 2).")
    monkeypatch.setenv("UDP_VLM_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(vlm, "runtime_ready", lambda: True)
    monkeypatch.setattr(vlm, "model_ready", lambda key: True)
    r.ask_about()
    a = r.ask_panel
    assert r.side.isVisible() and r.side.currentWidget() is a and a.engine.currentData() == "local"
    a.ask("Where does the author run?")
    assert wait(app, lambda: a._job is None and a._answer, 20)
    html_ = a.out.toHtml()
    assert "He runs along the Hooghly" in a.out.toPlainText() and "page:2" in html_
    assert "[page 2]" in asked[0]["messages"][0]["content"] and asked[0]["stream"] is True
    from PySide6.QtCore import QUrl
    a._link(QUrl("page:3"))
    assert r.page == 2                                                   # (a page number goes to the page)
    a.engine.setCurrentIndex(a.engine.findData("find"))
    a.ask("tea hills")
    assert "From the book" in a.out.toPlainText() and "p. 3" in a.out.toPlainText() and not a._answer
    a.ask("submarine")
    assert "Nothing in the book" in a.status.text()
    srv.shutdown()
    a.stop_ai()


def test_ask_about_a_selection_and_gemini_needs_consent(app, reader, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    r = reader
    r.s.gemini_api_key = "k"
    assert r.open_book(r._lib_.add(_text_pdf(tmp_path)))
    r.ask_about("select these   words")
    a = r.ask_panel
    assert a.q.text() == "Explain “select these words”" and a.engine.findData("gemini") >= 0
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *x, **k: QMessageBox.No))
    assert not a._gemini_ok() and not r.s.ask_gemini_consent           # (nothing sent without a yes)
    r.s.gemini_api_key = ""


# ------------------------------------------------------------------ editing the words of a crooked scan
@needs_tess
def test_a_crooked_scan_is_set_straight_then_its_words_can_be_edited(tmp_path, settings):
    from udp import pdf_edit, scan_edit
    doc = fitz.open(_scan(tmp_path, "", -4.0, "lean.pdf"))
    assert abs(scan_edit.lean_of(doc, 0) - 4.0) < 0.6
    assert scan_edit.straighten_page(doc, 0) and scan_edit.lean_of(doc, 0) == 0.0
    one = str(tmp_path / "one.pdf")
    doc.save(one)
    assert scan_edit.add_lines(doc, 0, scan_edit.recognise(one, 0)) >= 8
    blocks = [b for b in pdf_edit.text_blocks(doc, 0) if b.scan]
    first = next(b for b in blocks if "crooked" in b.text)
    assert first.text == "The quick brown fox jumps over the lazy dog. Rangvo reads crooked pages"
    pdf_edit.replace_text(doc, first, first.text.replace("crooked", "straight"))
    assert len(doc[0].search_for("straight")) == 1
    flat = fitz.open()
    flat.new_page().insert_text((72, 100), "Not a scan at all.")
    assert scan_edit.straighten_page(flat, 0) == 0.0                   # (a straight page is left alone)
