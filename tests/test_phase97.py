"""Phase 97 – the editor that gives freedom (the owner's master specification of 26 Nov and his judgment PDF: a web
page printed to PDF, its title bar printed over the first line of text, every line its own block, page-sized cards
and shadows).

Text is taken out by its own drawing commands, so text lying on other text is changed alone; lines with the page's
usual line pitch are one paragraph; white boxes and faint shadows are not borders; page-sized shadows never catch a
click, thin things are picked from a few pixels away, Alt + click reaches what is under; one click selects, a
double-click or Enter types; undo's copy is made ahead of time; the Boxes switch is gone."""
from __future__ import annotations

import os
import time
from collections import Counter

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _web_print(path) -> str:
    """A page like the owner's: a card with a faint shadow, a white title bar printed over the first line (its
    own smaller text), body lines each written on their own at a 1.875 × size pitch, a gap, a second paragraph."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    shape = page.new_shape()
    shape.draw_rect(fitz.Rect(23, 23, 573, 820))
    shape.finish(fill=(0, 0, 0), fill_opacity=0.04, color=None)                 # (a faint shadow)
    shape.draw_rect(fitz.Rect(28, 28, 567, 814))
    shape.finish(fill=(1, 1, 1), color=None)                                     # (the white card)
    shape.commit()
    size = 14
    lines = ["inter alia, that the plaintiffs and the proforma defendant",
             "blood brothers and sons of Jogendra Chandra Dutta Roy since",
             "deceased, by his first wife. The mother of the plaintiffs died",
             "in the year 1944 and in the year 1945 he married again."]
    y = 120.0
    for t in lines:
        page.insert_text((71, y), t, fontsize=size, fontname="tiro")
        y += 1.875 * size
    y += 1.875 * size                                                           # (a blank line: a new paragraph)
    for t in ("2. For the sake of convenience the parties will be referred",
              "to as they were arrayed before the learned Trial Court."):
        page.insert_text((71, y), t, fontsize=size, fontname="tiro")
        y += 1.875 * size
    shape = page.new_shape()
    shape.draw_rect(fitz.Rect(28, 92, 567, 117))
    shape.finish(fill=(1, 1, 1), color=None)                                     # (the sticky bar's white box…)
    shape.commit()
    page.insert_text((205, 116.4), "RAM CHANDRA MAHATO v. SADHA", fontsize=10, fontname="helv")   # (…on line 1)
    doc.save(str(path))
    return str(path)


def _chars(page) -> Counter:
    return Counter(chr(c[0]) for sp in page.get_texttrace() for c in sp["chars"] if chr(c[0]).strip())


def test_text_lying_on_other_text_is_changed_and_deleted_on_its_own(tmp_path):
    from udp import pdf_edit as pe
    path = _web_print(tmp_path / "web.pdf")
    for target in ("RAM CHANDRA", "inter alia"):
        for new in ("", "EDITED TEXT"):
            doc = fitz.open(path)
            block = next(b for b in pe.text_blocks(doc, 0) if b.text.startswith(target))
            before = _chars(doc[0])
            pe.replace_text(doc, block, (block.text + " " + new).strip() if new else "")    # (no refusal)
            want = before - Counter(c for c in block.text if c.strip()) + Counter(c for c in new if c.strip())
            assert not (want - _chars(doc[0])), (target, new)                  # (nothing else lost)
            other = "inter alia" if target == "RAM CHANDRA" else "RAM CHANDRA"
            assert other in doc[0].get_text()


def test_lines_at_the_usual_pitch_are_one_paragraph_and_white_boxes_are_no_borders(tmp_path):
    from udp import pdf_edit as pe
    doc = fitz.open(_web_print(tmp_path / "web.pdf"))
    blocks = pe.text_blocks(doc, 0)
    body = [b for b in blocks if b.size > 12]
    assert [len(b.lines) for b in body] == [4, 2]                          # (two paragraphs, not six lines)
    assert body[0].text.startswith("inter alia") and "1945 he married again." in body[0].text
    hs, _vs = pe._rules(doc, 0)
    assert not [h for h in hs if 100 < h[1] < 300]                         # (the white bar / card / shadow edges)


def test_a_cut_keeps_the_font_settings_for_the_text_after_it():
    import pymupdf as fz

    from udp import pdf_stream as ps
    doc = fz.open()
    page = doc.new_page()
    page.insert_text((50, 100), "first", fontsize=12)
    page.insert_text((50, 130), "second", fontsize=12)
    page.clean_contents()
    assert ps.drawn_text_groups(page) == 2
    assert ps.cut_text(page, {0})
    assert page.get_text().split() == ["second"]
    assert not ps.cut_text(page, {5})                                      # (no such text object: nothing done)


@pytest.fixture
def editor(tmp_path):
    from PySide6.QtWidgets import QApplication

    from udp import config
    from udp.gui import theme
    from udp.gui.pdf_page import PdfToolsPage
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    page = PdfToolsPage(config.Settings())
    page.resize(1366, 768)
    page.show()
    ed = page.show_tool("edit")
    ed.open_path(_web_print(tmp_path / "web.pdf"))
    end = time.time() + 20
    while ed.session is None and time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(30):
        app.processEvents()
    yield app, ed
    page.close()


def _pump(app, t=0.2):
    end = time.time() + t
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def test_clicks_skip_shadows_pick_thin_things_and_alt_reaches_under(editor):
    from PySide6.QtCore import Qt

    from udp import pdf_edit as pe
    app, ed = editor
    assert not hasattr(ed, "show_boxes")                                   # (the Boxes switch is gone)
    assert ed._pick(40, 600) is None                                       # (the card / shadow: empty paper)
    k = abs((fitz.Rect(0, 0, 1, 1) * ed.view.canvas.to_disp).width)
    para = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("2. For"))
    near = ed._pick(para.rect[2] + 5 / k, (para.rect[1] + para.rect[3]) / 2)     # (5 pixels beside it)
    assert near is not None and getattr(near, "text", "").startswith("2. For")
    assert ed._pick(para.rect[2] + 20 / k, (para.rect[1] + para.rect[3]) / 2) is None   # (20: empty paper)
    ed.view.canvas.mods = Qt.AltModifier
    seen = []
    for _ in range(3):
        ed._clicked(300, 113)
        seen.append(getattr(ed.sel, "text", getattr(ed.sel, "kind", ""))[:8])
    ed.view.canvas.mods = Qt.NoModifier
    assert seen[0] == "RAM CHAN" and seen[1] == "inter al"                # (the text under the title, then
    assert seen[2] not in ("RAM CHAN", "inter al")                        #  the white bar under both)


def test_one_click_selects_double_click_or_enter_types(editor):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from udp import pdf_edit as pe
    app, ed = editor
    c = ed.view.canvas
    b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("2. For"))
    pt = c.disp(fitz.Rect(b.rect)).center().toPoint()
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, pt)
    _pump(app)
    assert ed.inline.isVisible() and ed.inline.box_mode                    # selected, not typing
    QTest.keyClick(ed.inline, Qt.Key_X)
    assert ed.inline.toPlainText() == b.text                               # (a letter doesn't go in)
    QTest.keyClick(ed.inline, Qt.Key_Return)
    assert not ed.inline.box_mode                                          # Enter: typing
    ed._select(None, apply=False)
    _pump(app)
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, pt)
    _pump(app, 0.05)
    QTest.mouseDClick(ed.inline.viewport(), Qt.LeftButton, Qt.NoModifier, ed.inline.mapFromParent(pt))
    _pump(app)
    assert not ed.inline.box_mode                                          # a double-click: typing


def test_undo_copy_is_made_ahead_and_edits_are_quick(editor):
    from udp import pdf_edit as pe
    app, ed = editor
    _pump(app, 0.6)
    assert ed.session._ready is not None                                   # (made while nothing happened)
    b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("RAM"))
    ed._select(b, apply=False)
    t = time.time()
    ed._delete_selection()
    app.processEvents()
    assert time.time() - t < 1.5
    assert "RAM CHANDRA" not in ed.session.doc[0].get_text() and "inter alia" in ed.session.doc[0].get_text()
    assert ed.session.undo() and "RAM CHANDRA" in ed.session.doc[0].get_text()


def test_a_word_made_bold_italic_or_underlined_while_typing(editor):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    from udp import pdf_edit as pe
    app, ed = editor
    b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("2. For"))
    ed._select(b, apply=False)
    _pump(app)
    lines_before = len(ed.session.doc[0].get_drawings())
    QTest.keyClick(ed.inline, Qt.Key_Return)                               # typing
    cur = ed.inline.textCursor()
    start = ed.inline.toPlainText().index("convenience")
    cur.setPosition(start)
    cur.setPosition(start + len("convenience"), QTextCursor.KeepAnchor)
    ed.inline.setTextCursor(cur)
    QTest.keyClick(ed.inline, Qt.Key_B, Qt.ControlModifier)
    QTest.keyClick(ed.inline, Qt.Key_U, Qt.ControlModifier)
    assert ed._pending()
    ed._select(None)                                                       # a click outside keeps it
    _pump(app)
    spans = [(sp["text"], sp["flags"]) for bl in ed.session.doc[0].get_text("dict")["blocks"]
             for ln in bl.get("lines", []) for sp in ln["spans"]]
    bold = [t for t, f in spans if f & 16]
    assert any("convenience" in t for t in bold), spans
    assert not any("parties" in t for t in bold)                          # (only that word)
    assert len(ed.session.doc[0].get_drawings()) > lines_before            # (its underline)


def _browser_print(path, pages=3) -> str:
    doc = fitz.open()
    for n in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((24, 22), "11/22/26, 2:31 PM", fontsize=8)
        page.insert_text((180, 22), "CASE v. CASE | Calcutta High Court | Judgment", fontsize=8)
        page.insert_text((24, 830), "https://www.example.com/judgement/in/65c65d", fontsize=8)
        page.insert_text((540, 830), f"{n + 1}/{pages}", fontsize=8)
        page.insert_text((71, 64), f"Paragraph text of page {n + 1} that the title bar hides.", fontsize=14)
        shape = page.new_shape()
        shape.draw_rect(fitz.Rect(28, 28, 567, 72))
        shape.finish(fill=(1, 1, 1), color=None)                           # (the site's bar over the line)
        shape.draw_rect(fitz.Rect(23, 23, 573, 820))
        shape.finish(fill=(0, 0, 0), fill_opacity=0.04, color=None)        # (a faint shadow)
        shape.commit()
        page.insert_text((205, 50), "CASE v. CASE", fontsize=10)
        page.insert_text((71, 120), f"The judgment's own words on page {n + 1}.", fontsize=14)
    doc.set_metadata({"creator": "Mozilla/5.0 (Windows NT 10.0) Chrome/158.0 Safari/537.36 Edg/158.0",
                      "producer": "Skia/PDF m158"})
    doc.save(str(path))
    return str(path)


def test_a_web_page_printed_to_pdf_is_cleaned_up(tmp_path):
    from udp import web_print
    doc = fitz.open(_browser_print(tmp_path / "web.pdf"))
    assert web_print.is_web_print(doc)
    told = web_print.clean(doc)
    assert told["lines"] >= 3 * 4 and told["boxes"] == 3 and told["shadows"] == 3
    for n, page in enumerate(doc):
        text = page.get_text()
        assert "2:31 PM" not in text and "https://" not in text and f"{n + 1}/3" not in text
        assert "CASE v. CASE" not in text                                   # (the site's repeated bar)
        assert f"The judgment's own words on page {n + 1}." in text
        assert f"Paragraph text of page {n + 1} that the title bar hides." in text
    pix = doc[0].get_pixmap(clip=fitz.Rect(71, 50, 300, 68))               # (the hidden line shows now)
    assert min(pix.samples) < 100
    plain = fitz.open()
    plain.new_page().insert_text((72, 72), "A letter.")
    assert not web_print.is_web_print(plain)
