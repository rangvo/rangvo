"""Phase 98 – calm controls and safe files (the owner's points 9–18 of 26 Nov, as planned in PHASES.md).

Part 1, the style buttons: B I U S as flat icon toggles and a 4-button align bar in one row, shortcuts only in the
tooltips; on the selected words while typing, else on the whole text; "mixed" when only some of the text has the
style; strikethrough written for real; Italic dimmed for a font that has no italic."""
from __future__ import annotations

import os

import pymupdf as fitz
import pytest

from .test_phase97 import _pump, _web_print, editor  # noqa: F401  (editor: the fixture)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _para(ed):
    from udp import pdf_edit as pe
    return next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("inter alia"))


def _spans(doc, clip=None):
    return [(sp["text"], sp["flags"]) for bl in doc[0].get_text("dict", clip=clip)["blocks"]
            for ln in bl.get("lines", []) for sp in ln["spans"]]


def _select_word(ed, word):
    from PySide6.QtGui import QTextCursor
    cur = ed.inline.textCursor()
    start = ed.inline.toPlainText().index(word)
    cur.setPosition(start)
    cur.setPosition(start + len(word), QTextCursor.KeepAnchor)
    ed.inline.setTextCursor(cur)


def test_the_style_row_is_flat_icon_buttons_with_shortcuts_in_tooltips(editor):
    from PySide6.QtWidgets import QCheckBox, QComboBox

    from udp.gui import style_bar as sb
    app, ed = editor
    ed._select(_para(ed), apply=False)
    _pump(app)
    assert ed.props.currentIndex() != 0
    for b in (ed.t_bold, ed.t_italic, ed.t_under, ed.t_strike, *ed.t_align.buttons):
        assert isinstance(b, sb.StyleToggle) and b.isVisible() and not b.text()
        assert len(b.toolTip()) <= 45 and b.width() <= 30
    assert ed.t_bold.toolTip() == "Bold (Ctrl+B)" and "Ctrl+Shift+X" in ed.t_strike.toolTip()
    assert not isinstance(ed.t_align, QComboBox) and not isinstance(ed.t_bold, QCheckBox)
    # one row: the align bar sits beside the style buttons
    assert abs(ed.t_align.mapTo(ed, ed.t_align.rect().center()).y() -
               ed.t_bold.mapTo(ed, ed.t_bold.rect().center()).y()) <= 2
    # a click never flips a button by itself (the editor decides); one click aligns
    ed.t_align.buttons[2].click()
    assert ed.t_align.currentData() == "right" and ed.t_align.buttons[2].look() == "on"
    assert [b.look() for b in ed.t_align.buttons].count("on") == 1


def test_bold_on_the_whole_text_and_a_struck_underlined_word(editor):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    app, ed = editor
    para = _para(ed)
    ed._select(para, apply=False)
    _pump(app)
    assert ed.inline.box_mode and ed.t_bold.look() == "off"
    ed.t_bold.click()                                   # selected, not typing: the whole text
    assert ed.t_bold.isChecked() and ed.t_bold.look() == "on"
    QTest.keyClick(ed.inline, Qt.Key_Return)            # typing
    _select_word(ed, "brothers")
    ed.t_under.click()
    QTest.keyClick(ed.inline, Qt.Key_X, Qt.ControlModifier | Qt.ShiftModifier)
    assert ed.t_strike.look() == "on" and ed.t_under.look() == "off"   # (one line per letter: struck now)
    _select_word(ed, "sons")
    ed.t_under.click()
    ed.inline.moveCursor(ed.inline.textCursor().MoveOperation.End)
    assert ed.t_under.look() == "mixed" and ed.t_bold.look() == "on"   # (the whole text: some of it underlined)
    before = len(ed.session.doc[0].get_drawings())
    ed._select(None)                                    # a click outside keeps it
    _pump(app)
    spans = _spans(ed.session.doc, fitz.Rect(para.rect) + (2, 2, -2, -2))
    words = [t for t, f in spans if t.strip()]
    mine = [(t, f) for t, f in spans if t.strip() and t.strip() in para.text.replace("\n", " ")]
    assert len(mine) >= 3 and all(f & 16 for t, f in mine), spans          # all of it bold (not the title bar)
    marks = [it for d in ed.session.doc[0].get_drawings() for it in d["items"] if it[0] == "l"]
    assert len(marks) >= 2                                              # its underline and its line through
    assert "brothers" in ed.session.doc[0].get_text()


def test_bold_on_selected_words_only_and_mixed_shows(editor):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    app, ed = editor
    ed._select(_para(ed), apply=False)
    _pump(app)
    QTest.keyClick(ed.inline, Qt.Key_Return)
    _select_word(ed, "plaintiffs")
    ed.t_bold.click()
    assert ed.t_bold.look() == "on" and not ed.t_bold.isChecked()     # (the box itself stays regular)
    _select_word(ed, "plaintiffs and the")
    assert ed.t_bold.look() == "mixed"
    ed._select(None)
    _pump(app)
    bold = [t for t, f in _spans(ed.session.doc) if f & 16]
    assert any("plaintiffs" in t for t in bold) and not any("brothers" in t for t in bold)


def test_italic_dims_for_a_font_without_one(editor, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from udp import pdf_edit as pe
    app, ed = editor
    monkeypatch.setattr(pe, "has_italic", lambda name: False)
    ed._select(_para(ed), apply=False)
    _pump(app, 0.5)
    assert not ed.t_italic.isEnabled() and ed.t_italic.toolTip() == "This font has no italic"
    assert ed.t_bold.isEnabled()
    QTest.keyClick(ed.inline, Qt.Key_I, Qt.ControlModifier)
    assert "no italic" in ed.result.msg.text() and not ed._styled_dirty
    monkeypatch.setattr(pe, "has_italic", lambda name: True)
    ed._font_info()
    assert ed.t_italic.isEnabled() and ed.t_italic.toolTip() == "Italic (Ctrl+I)"


def test_has_italic_reads_the_installed_cuts(monkeypatch):
    from udp import pdf_edit as pe
    monkeypatch.setattr(pe, "font_index", lambda: {
        "noto sans bengali": {"name": "Noto Sans Bengali", "regular": "a.ttf", "bold": "b.ttf"},
        "dejavu serif": {"name": "DejaVu Serif", "regular": "c.ttf", "italic": "d.ttf"}})
    monkeypatch.setattr(pe, "_norm", lambda n: n.lower())
    assert not pe.has_italic("Noto Sans Bengali")
    assert pe.has_italic("DejaVu Serif") and pe.has_italic("Helvetica") and pe.has_italic("Unknown Font")


def test_runs_with_strikethrough_and_old_runs_still_written(tmp_path):
    from udp import pdf_edit as pe
    doc = fitz.open()
    doc.new_page()
    pe.add_text(doc, 0, (72, 72, 400, 120), "keep this gone", size=14,
                styled=[("keep this ", False, False, False, False), ("gone", False, False, False, True)])
    assert "gone" in doc[0].get_text()
    lines = [d for d in doc[0].get_drawings() if d["rect"].height < 3]
    assert lines and all(r.x0 > 120 for r in (d["rect"] for d in lines))      # (through "gone" only)
    b = next(x for x in pe.text_blocks(doc, 0) if "keep" in x.text)
    pe.replace_text(doc, b, "keep this gone", styled=[("keep ", True, False, False), ("this gone", False, False, False)])
    assert any("keep" in t and f & 16 for t, f in _spans(doc))


# ================================================================== part 2: signed PDFs (point 17)
@pytest.fixture
def signed_pdf(tmp_path, monkeypatch):
    from udp import pdf_sign as ps
    if not ps.available():
        pytest.skip("signing library not installed")
    d = tmp_path / "certs"
    (d / "trusted").mkdir(parents=True)
    monkeypatch.setattr(ps, "certs_dir", lambda: str(d))
    pfx = ps.make_certificate("Tester", "secret1")
    src = str(tmp_path / "order.pdf")
    doc = fitz.open()
    doc.new_page().insert_text((72, 100), "The court orders as follows.", fontsize=12)
    doc.save(src)
    out = str(tmp_path / "order_signed.pdf")
    ps.sign(src, out, {"kind": "pfx", "path": pfx, "password": "secret1"}, visible=False)
    return out


def test_a_signed_pdf_is_never_written_over(signed_pdf, tmp_path):
    from udp import pdf_edit as pe
    from udp import pdf_tools as pt
    s = pe.EditSession(signed_pdf)
    assert s.signed == 1
    with open(signed_pdf, "rb") as fh:
        orig = fh.read()
    with pytest.raises(pt.PdfError, match="signed"):
        s.save_as(signed_pdf)
    copy = str(tmp_path / "order_edited.pdf")
    s.save_as(copy)
    with open(signed_pdf, "rb") as fh:
        assert fh.read() == orig                       # the original untouched
    assert pe.EditSession(copy).signed == 0            # (the copy's signature is broken already – no warning)
    plain = pe.EditSession(str(tmp_path / "order.pdf"))
    assert plain.signed == 0


def test_the_editor_says_so_and_save_goes_to_a_copy(editor, signed_pdf, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog
    app, ed = editor
    ed.open_path(signed_pdf)
    _pump(app, 0.5)
    assert "digitally signed" in ed.result.msg.text()
    copy = str(tmp_path / "order_copy.pdf")
    asked = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (asked.append(a) or copy, ""))
    with open(signed_pdf, "rb") as fh:
        orig = fh.read()
    ed._save()                                          # Save → Save as (no "overwrite?" question)
    assert asked and os.path.exists(copy)
    with open(signed_pdf, "rb") as fh:
        assert fh.read() == orig


# ================================================================== part 3: moving round the page (point 15)
def _mouse(w, kind, pos, buttons):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    button = Qt.NoButton if kind == QEvent.MouseMove else buttons
    QApplication.sendEvent(w, QMouseEvent(kind, QPointF(pos), QPointF(w.mapToGlobal(pos.toPoint())), button, buttons,
                                          Qt.NoModifier))


def test_space_and_drag_moves_round_the_page(editor, monkeypatch):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QCursor
    from PySide6.QtTest import QTest
    app, ed = editor
    v = ed.view
    v.set_zoom(2.0)
    _pump(app, 0.5)
    sb_v, sb_h = v.area.verticalScrollBar(), v.area.horizontalScrollBar()
    assert sb_v.maximum() > 200 and sb_h.maximum() > 50
    sb_v.setValue(100)
    sb_h.setValue(40)
    vp = v.area.viewport()
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: vp.mapToGlobal(vp.rect().center())))
    v.canvas.setFocus()
    QTest.keyPress(v.canvas, Qt.Key_Space)
    assert v._space and v.canvas.cursor().shape() == Qt.OpenHandCursor
    sel_before = ed.sel
    c = QPointF(v.canvas.width() / 2, 300)
    _mouse(v.canvas, QEvent.MouseButtonPress, c, Qt.LeftButton)
    _mouse(v.canvas, QEvent.MouseMove, c + QPointF(-30, -60), Qt.LeftButton)
    assert sb_v.value() == 160 and sb_h.value() == 70            # (dragged up-left: the page moves with the hand)
    _mouse(v.canvas, QEvent.MouseButtonRelease, c + QPointF(-30, -60), Qt.LeftButton)
    QTest.keyRelease(v.canvas, Qt.Key_Space)
    assert not v._space and ed.sel is sel_before                  # nothing selected by the drag


def test_space_types_a_space_while_typing(editor, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QCursor
    from PySide6.QtTest import QTest
    app, ed = editor
    vp = ed.view.area.viewport()
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: vp.mapToGlobal(vp.rect().center())))
    ed._select(_para(ed), apply=False)
    _pump(app)
    QTest.keyClick(ed.inline, Qt.Key_Return)                       # typing
    ed.inline.setFocus()
    ed.inline.moveCursor(ed.inline.textCursor().MoveOperation.End)
    QTest.keyClick(ed.inline, Qt.Key_Space)
    assert ed.inline.toPlainText().endswith(" ") and not ed.view._space


def test_a_300_page_pdf_opens_quickly(editor, tmp_path):
    import time
    app, ed = editor
    p = str(tmp_path / "big.pdf")
    doc = fitz.open()
    for k in range(300):
        pg = doc.new_page()
        pg.insert_text((72, 72), f"Page {k + 1}", fontsize=14)
        pg.insert_textbox(fitz.Rect(72, 100, 520, 760), ("The quick brown fox jumps over the lazy dog. " * 60),
                          fontsize=10)
    doc.save(p)
    t = time.perf_counter()
    ed.open_path(p)
    app.processEvents()
    took = time.perf_counter() - t
    assert ed.session.doc.page_count == 300 and ed.view.canvas.isVisible()
    assert took < 1.5, took                                       # (0.5 s on the owner's PC is the aim – measured)
    t = time.perf_counter()
    ed.view.go(250)
    app.processEvents()
    assert time.perf_counter() - t < 0.5


# ================================================================== part 4: checks (points 12, 13, 16)
def test_redact_removes_the_text_the_picture_pixels_and_lines_under_it(tmp_path):
    from udp import pdf_tools as pt
    src = str(tmp_path / "secret.pdf")
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((72, 100), "Account 4455 secret", fontsize=12)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 100), False)
    pix.set_rect(pix.irect, (200, 30, 30))
    pg.insert_image(fitz.Rect(300, 300, 400, 400), pixmap=pix)
    pg.draw_line((72, 200), (200, 200), color=(0, 0, 1), width=2)
    doc.save(src)
    out = pt.redact(src, str(tmp_path / "out.pdf"),
                    [pt.Mark(0, (70, 85, 250, 105)), pt.Mark(0, (300, 300, 350, 400)), pt.Mark(0, (100, 195, 120, 205))])
    d = fitz.open(out)
    assert "secret" not in d[0].get_text() and "4455" not in d[0].get_text()
    img = d[0].get_images()[0]
    left = fitz.Pixmap(d, img[0])
    assert left.pixel(10, 50) != (200, 30, 30) and left.pixel(90, 50) == (200, 30, 30)   # pixels gone, rest kept
    assert not [dr for dr in d[0].get_drawings() if dr.get("color") == (0.0, 0.0, 1.0)]  # the line touched: gone


def test_foolscap_is_a_page_size():
    from udp import page_merge, pdf_pages
    name, w, h = pdf_pages.PAPERS["foolscap"]
    assert "Foolscap" in name and (w, h) == (612.0, 972.0)                 # 8.5 × 13.5 inches
    assert page_merge.PAPERS["foolscap"] == (215.9, 342.9) and "foolscap" in page_merge.PAPER_NAMES


def test_saving_keeps_one_copy_of_a_picture_stored_many_times(tmp_path):
    """A browser's print stores the same picture again on every page; Save (garbage=4) keeps one."""
    from udp import pdf_edit as pe
    from udp.pdf_tools import save
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 300, 300), False)
    pix.set_rect(pix.irect, (20, 120, 200))
    one = fitz.open()
    one.new_page().insert_image(fitz.Rect(72, 72, 272, 272), pixmap=pix)
    one.save(str(tmp_path / "one.pdf"))
    src = str(tmp_path / "many.pdf")
    doc = fitz.open()
    for _k in range(5):
        doc.insert_pdf(fitz.open(str(tmp_path / "one.pdf")))     # (each page brings its own copy)
    doc.save(src)

    def images(path):
        d = fitz.open(path)
        return sum(1 for x in range(1, d.xref_length()) if d.xref_get_key(x, "Subtype")[1] == "/Image")
    assert images(src) == 5
    save(fitz.open(src), str(tmp_path / "g3.pdf"), garbage=3)
    assert images(str(tmp_path / "g3.pdf")) == 5                 # (the tidy of before kept all five)
    s = pe.EditSession(src)
    s.dirty = True
    s.save_as(str(tmp_path / "out.pdf"))
    out = fitz.open(str(tmp_path / "out.pdf"))
    assert images(str(tmp_path / "out.pdf")) == 1 and out.page_count == 5 and len(out[4].get_images()) == 1


@pytest.mark.parametrize("kind", ["rotated", "cropped"])
def test_text_on_a_rotated_or_cropped_page_is_edited_in_place(tmp_path, kind):
    """Point 11: PyMuPDF gives the editor top-left, unrotated page points – a rotated or cropped page edits right."""
    from udp import pdf_edit as pe
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((100, 200), "Original line of text", fontsize=12)
    if kind == "rotated":
        pg.set_rotation(90)
    else:
        pg.set_cropbox(fitz.Rect(50, 100, 500, 700))
    b = next(x for x in pe.text_blocks(doc, 0) if "Original" in x.text)
    before = fitz.Rect(b.rect)
    pe.replace_text(doc, b, "Changed line of text")
    words = doc[0].get_text("words")
    assert "Original" not in doc[0].get_text() and any(w[4] == "Changed" for w in words)
    w = next(w for w in words if w[4] == "Changed")
    assert abs(w[0] - before.x0) < 3 and abs(w[1] - before.y0) < 4          # where it was
    assert doc[0].rotation == (90 if kind == "rotated" else 0)
