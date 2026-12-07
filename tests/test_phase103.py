"""Phase 103 – every PDF opens up: text inside forms (containers) changed alone – unpacked into the page when other
text lies across it; another text on the same line never wiped with it; a letter the PDF's font lacks borrowed for
that letter only; the "runs over" hint; comments and form fields in the objects list with Flatten; slanted text
editable (Bengali joined); raised letters raised in the typing box; a two-line web paragraph kept one. Plus two
small fixes: a page put back from its own window stays hidden behind the current one; reading pace counts only
pages turned one after another."""
from __future__ import annotations

import io
import math
import os
import time

import pymupdf as fitz
import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _lines(doc, pno=0):
    return [t for t in doc[pno].get_text().split("\n") if t.strip()]


# ------------------------------------------------------------------ forms and text across text
def _overlap(wrap: bool, pages: int = 1):
    src = fitz.open()
    sp = src.new_page()
    sp.insert_text((72, 100), "Court of the first instance", fontsize=12)
    sp.insert_text((80, 102), "PRINTED OVER IT", fontsize=12)          # another text object across the line
    if not wrap:
        return src
    doc = fitz.open()
    for _ in range(pages):
        p = doc.new_page()
        p.show_pdf_page(p.rect, src, 0)                                 # the same form on every page
    return doc


@pytest.mark.parametrize("wrap", [False, True])
def test_text_printed_across_a_line_is_never_wiped_with_it(wrap):
    from udp import pdf_edit as pe
    doc = _overlap(wrap, pages=2 if wrap else 1)
    b = next(x for x in pe.text_blocks(doc, 0) if "Court" in x.text)
    pe.replace_text(doc, b, "Court of appeal")
    assert sorted(_lines(doc)) == ["Court of appeal", "PRINTED OVER IT"]
    if wrap:                                                            # the other page's copy of the form: as it was
        assert sorted(_lines(doc, 1)) == ["Court of the first instance", "PRINTED OVER IT"]


def test_a_form_is_unpacked_only_when_the_page_looks_exactly_the_same():
    from udp import pdf_stream
    doc = _overlap(True, pages=2)
    pix = doc[0].get_pixmap(dpi=48).samples
    assert pdf_stream.unpack_text_forms(doc[0]) >= 1
    assert doc[0].get_pixmap(dpi=48).samples == pix and not pdf_stream._forms_of(doc[0])
    assert pdf_stream._forms_of(doc[1])                                 # (page 2 keeps its form)


def test_part_of_reads_the_texts_own_words():
    from udp.pdf_edit import _part_of
    assert _part_of("Court", "Court of the first instance") and _part_of("first", "Court of the first instance")
    assert not _part_of("PRINTED", "Court of the first instance")


# ------------------------------------------------------------------ a letter the PDF's font lacks
def _subset_pdf(path):
    from fontTools import subset
    from fontTools.ttLib import TTFont
    src = next((p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
                            "C:/Windows/Fonts/georgia.ttf") if os.path.exists(p)), None)
    if src is None:
        pytest.skip("no font file to make a subset from")
    f = TTFont(src)
    opts = subset.Options()
    opts.name_IDs = ["*"]
    sub = subset.Subsetter(opts)
    sub.populate(text="Thecourtodrsfinal pg")
    sub.subset(f)
    for rec in f["name"].names:
        if rec.nameID in (1, 3, 4, 6, 16):
            rec.string = "BrandSerifX-Regular" if rec.nameID == 6 else "BrandSerifX"
    b = io.BytesIO()
    f.save(b)
    doc = fitz.open()
    p = doc.new_page()
    p.insert_font(fontname="BS", fontbuffer=b.getvalue())
    p.insert_text((72, 100), "The court order is final", fontname="BS", fontsize=14)
    doc.save(str(path))
    return fitz.open(str(path))


def _fonts(doc):
    return [(s["text"], s["font"]) for b in doc[0].get_text("dict")["blocks"] for ln in b.get("lines", [])
            for s in ln["spans"]]


def test_only_the_missing_letters_come_from_the_matched_font(tmp_path):
    from udp import pdf_edit as pe
    doc = _subset_pdf(tmp_path / "s.pdf")
    b = next(x for x in pe.text_blocks(doc, 0) if "court" in x.text)
    pe.replace_text(doc, b, "The court order is finally 50 paid")
    spans = _fonts(doc)
    own = "".join(t for t, f in spans if "BrandSerifX" in f)
    other = "".join(t for t, f in spans if "BrandSerifX" not in f)
    assert "The court order is final" in own and "paid" in own          # (before: the whole line changed font)
    assert set(other.replace(" ", "")) == {"y", "5", "0"}
    assert doc[0].search_for("finally")


def test_a_paragraph_laid_out_again_borrows_too_and_stays_searchable(tmp_path):
    from udp import pdf_edit as pe
    doc = _subset_pdf(tmp_path / "s.pdf")
    b = next(x for x in pe.text_blocks(doc, 0) if "court" in x.text)
    pe.replace_text(doc, b, "The court order is final\nand he paid 50", frame=tuple(fitz.Rect(b.box) + (0, 0, 60, 30)))
    spans = _fonts(doc)
    assert any("BrandSerifX" in f and "final" in t for t, f in spans)
    assert all("BrandSerifX" not in f for t, f in spans if "50" in t)
    assert doc[0].search_for("final")                                   # (no "fi" joined into one glyph)


# ------------------------------------------------------------------ runs over
def test_the_hint_names_what_the_grown_text_now_covers():
    from udp import pdf_edit as pe
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((72, 100), "Short", fontsize=12)
    p.insert_text((200, 100), "Amount due", fontsize=12)
    b = next(x for x in pe.text_blocks(doc, 0) if x.text == "Short")
    around = pe.items_around(doc, 0, b.rect)
    assert [lbl for _r, lbl in around] == ["“Amount due”"]
    assert pe.runs_over(around, fitz.Rect(72, 90, 150, 104)) == ""
    assert pe.runs_over(around, fitz.Rect(72, 90, 260, 104)) == "“Amount due”"


# ------------------------------------------------------------------ comments and form fields
def _annotated():
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((72, 60), "A page with comments", fontsize=12)
    p.add_text_annot((100, 100), "Check this date")
    p.add_stamp_annot(fitz.Rect(300, 300, 450, 350), stamp=0)
    w = fitz.Widget()
    w.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    w.field_name = "Name"
    w.rect = fitz.Rect(100, 200, 300, 220)
    w.field_value = "Tanmoy"
    p.add_widget(w)
    return doc


def test_comments_and_fields_are_objects_that_can_be_flattened():
    from udp import page_objects as po
    doc = _annotated()
    items = po.annotations(doc, 0)
    kinds = sorted((i.kind, i.what) for i in items)
    assert kinds == [("comment", "Stamp"), ("comment", "Sticky note"), ("field", "Text field")]
    assert all(po.is_object(i) for i in items) and any(isinstance(o, po.AnnotItem) for o in po.objects(doc, 0))
    note = next(i for i in items if i.what == "Sticky note")
    assert po.label(note) == "Sticky note: Check this date"
    po.move(doc, note, (150, 150, 166, 166))
    assert fitz.Rect(next(i for i in po.annotations(doc, 0) if i.what == "Sticky note").rect).x0 == 150
    assert po.flatten(doc, "comment") == 2
    assert [i.kind for i in po.annotations(doc, 0)] == ["field"] and "APPROVED" in doc[0].get_text()
    field = po.annotations(doc, 0)[0]
    po.remove(doc, field)
    assert po.annotations(doc, 0) == []


def test_the_objects_list_shows_them_in_their_own_groups(qapp_85, settings, monkeypatch, tmp_path):  # noqa: F811
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    path = str(tmp_path / "a.pdf")
    _annotated().save(path)
    pg = PdfToolsPage(settings)
    pg.resize(1366, 768)
    pg.show()
    ed = pg.show_tool("edit")
    ed.open_path(path)
    qapp_85.processEvents()
    ed._toggle_objects(True)
    rows = [ed.obj_list.item(i) for i in range(ed.obj_list.count())]
    heads = [(r.text(), r.data(ed.ROLE_ANNOTS)) for r in rows if r.data(ed.ROLE_ANNOTS)]
    assert heads == [("Comments and stamps (2)", "comment"), ("Form fields (1)", "field")]
    texts = [r.text() for r in rows]
    assert texts.index("Comments and stamps (2)") > texts.index("Text: A page with comments")
    assert ed.flatten("field") == 1 and "flattened" in ed.result.msg.text()
    pg.close()


# ------------------------------------------------------------------ slanted text
def _slanted(word="CONFIDENTIAL", under=True):
    doc = fitz.open()
    p = doc.new_page()
    if under:
        for i in range(12):
            p.insert_text((72, 300 + i * 16), "The respondent shall appear before the court on Monday next.",
                          fontsize=11)
    o = fitz.Point(120, 520)
    p.insert_text(o, word, fontsize=60, color=(0.8, 0.8, 0.8), morph=(o, fitz.Matrix(35)))
    return doc


def test_a_slanted_watermark_is_a_block_and_changes_at_its_angle():
    from udp import pdf_edit as pe
    doc = _slanted()
    body = [t for t in _lines(doc) if "respondent" in t]
    s = next(b for b in pe.text_blocks(doc, 0) if b.slant)
    assert s.text == "CONFIDENTIAL" and abs(s.slant - 35) < 0.1
    pe.replace_text(doc, s, "COPY")
    assert [t for t in _lines(doc) if "respondent" in t] == body        # the text under it: every line kept
    new = next(b for b in pe.text_blocks(doc, 0) if b.slant)
    assert new.text == "COPY" and abs(new.slant - 35) < 0.1
    assert math.dist(new.origin, (120, 520)) < 0.5


def test_slanted_bengali_is_joined(tmp_path):
    from udp import pdf_edit as pe
    doc = _slanted("DRAFT", under=False)
    s = next(b for b in pe.text_blocks(doc, 0) if b.slant)
    pe.replace_text(doc, s, "খসড়া")
    assert "DRAFT" not in doc[0].get_text() and doc[0].get_text().strip()
    assert any("Bengali" in f[3] for f in doc[0].get_fonts(full=True)) or doc[0].get_xobjects()


# ------------------------------------------------------------------ two-line web paragraph; raised letters
def test_a_two_line_web_paragraph_stays_one():
    from udp import pdf_edit as pe
    doc = fitz.open()
    p1 = doc.new_page()
    for i in range(6):
        p1.insert_text((72, 100 + i * 22.5), f"Line {i} of a long paragraph printed from a web page", fontsize=12)
    p2 = doc.new_page()
    p2.insert_text((72, 100), "Heading of the second page", fontsize=20)
    p2.insert_text((72, 160), "Only two lines are left of this", fontsize=12)
    p2.insert_text((72, 182.5), "paragraph on the second page", fontsize=12)
    texts = [b.text for b in pe.text_blocks(doc, 1)]
    assert len(texts) == 2 and "Only two lines" in texts[1] and "second page" in texts[1]


def test_raised_letters_are_raised_in_the_typing_box(qapp_85):  # noqa: F811
    from PySide6.QtGui import QTextCharFormat, QTextCursor

    from udp.gui.pdf_page import InlineEditor
    ed = InlineEditor()
    ed.setPlainText("1st floor")
    ed.raise_letters(["", "sup", "sup", "", "", "", "", "", ""])
    cur = QTextCursor(ed.document())
    cur.setPosition(2)
    assert cur.charFormat().verticalAlignment() == QTextCharFormat.AlignSuperScript
    cur.setPosition(5)
    assert cur.charFormat().verticalAlignment() == QTextCharFormat.AlignNormal
    assert [r[0] for r in ed.runs()] == ["1st floor"]                  # (the runs – what's written – unchanged)


# ------------------------------------------------------------------ the two small fixes
def test_reading_pace_counts_only_pages_turned_one_after_another():
    from udp.reading_log import ReadingClock
    c = ReadingClock(page=0, now=0)
    for p in (1, 2):
        c.poke(p, now=1)
    assert c.read_pages == 0                                            # (a run starts counting at 3 pages)
    c.poke(3, now=2)
    assert c.read_pages == 3
    c.poke(201, now=3)                                                  # a jump: not reading
    assert c.read_pages == 3
    for p in (202, 203, 204):
        c.poke(p, now=4)
    assert c.read_pages == 6


def test_the_pace_ignores_a_jump_in_older_history(tmp_path):
    from udp.library import Book, Library
    lib = Library(tmp_path / "l.db")
    b = Book(id="b1", path=str(tmp_path / "x.pdf"), title="X")
    lib.add_session(b, time.time(), 30, 0, 200)                        # older row: 200 "pages" in 30 s – a jump
    lib.add_session(b, time.time(), 600, 10, 20, read_pages=10)        # 10 pages in 10 minutes
    assert abs(lib.pace() - 1.0) < 0.01 or lib.pace() == 0.0
    lib.add_session(b, time.time(), 600, 20, 30, read_pages=10)
    assert abs(lib.pace() - 1.0) < 0.01                                 # 1 minute a page – the jump left out
    lib.close()


def test_a_page_put_back_behind_another_stays_hidden(qapp_85):  # noqa: F811
    """The owner: Downloads, put back from its own window, painted over Link Grabber."""
    from PySide6.QtWidgets import QLabel, QStackedWidget, QVBoxLayout, QWidget

    from udp.gui.layout import LayoutManager

    class Win(QWidget):                                                 # just what the layout manager uses
        def __init__(self):
            super().__init__()
            self.stack = QStackedWidget(self)
            QVBoxLayout(self).addWidget(self.stack)
            self.pages = {}
            for key in ("downloads", "grabber"):
                holder = QWidget()
                QVBoxLayout(holder).addWidget(QLabel(key))
                self.pages[key] = holder
                self.stack.addWidget(holder)
            self._quitting = False

        def page(self, key):
            return self.pages[key]

        def show_page(self, key):
            self.stack.setCurrentWidget(self.pages[key])

        def bring_to_front(self):
            pass

        def layout_changed(self):
            pass

    w = Win()
    w.resize(600, 400)
    w.show()
    lm = LayoutManager(w)
    lm._title = lambda key: (key.title(), "download")
    lm.detach("downloads", "window", show=False)
    w.show_page("grabber")                                              # the Grabber is on view
    lm.attach("downloads")                                              # the window closed: Downloads comes back
    qapp_85.processEvents()
    assert w.stack.currentWidget() is w.pages["grabber"]
    assert not w.pages["downloads"].isVisible() and w.pages["grabber"].isVisible()
    lm.windows["downloads"].close()
    w.close()


def test_slanted_text_that_would_leave_the_page_is_refused_untouched():
    from udp import pdf_edit as pe
    doc = _slanted(under=False)
    s = next(b for b in pe.text_blocks(doc, 0) if b.slant)
    with pytest.raises(ValueError, match="off the page"):
        pe.replace_text(doc, s, "CONFIDENTIAL COPY FOR THE PETITIONER ONLY")
    assert "CONFIDENTIAL" in doc[0].get_text()                          # (nothing changed)
