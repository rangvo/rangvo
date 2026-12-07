"""Phase 100 – the PDF Edit panel: the font note as a pill that never gets cut off, no spelling marks in the panel's
text box, the file bar showing the file's name, Undo beside "Deleted", background boxes in a folded group, and
raised / lowered letters (1st, H₂O) joined to their line and kept so when the text is rewritten."""
from __future__ import annotations

import io
import os

import pymupdf as fitz

from .test_phase97 import _pump, _web_print, editor  # noqa: F401  (editor: the fixture)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _para(ed):
    from udp import pdf_edit as pe
    return next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("inter alia"))


# ------------------------------------------------------------------ 1. the note pill; spelling only on the page
def test_the_font_note_is_one_line_that_opens_and_is_never_cut_off(editor):
    from udp.gui.style_bar import FitStack, NotePill
    app, ed = editor
    assert isinstance(ed.t_info, NotePill) and isinstance(ed.props, FitStack)
    ed.s.pdf_note_open = False
    ed.t_info.set_open(False)
    ed._select(_para(ed), apply=False)
    _pump(app, 0.4)
    pill = ed.t_info
    assert pill.isVisible() and pill.summary.text() and "\n" not in pill.summary.text()
    assert len(pill.summary.text()) <= 70 and not pill.details.isVisible() and pill.more.isVisible()
    assert "Font in the PDF:" in pill.text()                      # (the whole note is still there)
    pill.more.click()                                            # open it: the details, all of them, visible
    _pump(app, 0.3)
    assert pill.details.isVisible() and ed.s.pdf_note_open is True
    inner = ed.props_scroll.widget()
    bottom = pill.mapTo(inner, pill.rect().bottomLeft()).y()
    assert bottom <= inner.height()                              # nothing cut off: the panel is as tall as it needs
    assert inner.height() >= ed.props.heightForWidth(inner.width()) - 1
    pill.more.click()
    _pump(app, 0.2)
    assert not pill.details.isVisible() and ed.s.pdf_note_open is False


def test_spelling_marks_only_on_the_page(editor):
    _app, ed = editor
    assert getattr(ed.inline, "_udp_spell", None) is not None
    assert getattr(ed.t_text, "_udp_spell", None) is None


# ------------------------------------------------------------------ 2. the file bar; Undo beside "Deleted"
def test_the_file_bar_shows_the_name_and_the_whole_path_when_you_click_in(editor):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QFocusEvent
    _app, ed = editor
    # (Phase 109.5, the owner: in Edit text & pictures the tab names the PDF and the top bar shows where it is –
    #  its whole path; every other tool's file field still shows the name, checked here on one of the same kind)
    assert ed.file.edit.text() == os.path.normpath(ed.session.path)
    from udp.gui.pdf_page import FileField
    f = FileField()
    f.accept(ed.session.path)
    full = ed.session.path
    assert f.edit.text() == os.path.basename(full) and f.path == full
    assert f.edit.toolTip() == os.path.normpath(full)
    f.eventFilter(f.edit, QFocusEvent(QEvent.FocusIn))
    assert f.edit.text() == full and f.path == full               # clicking in: the whole path, to edit
    f.eventFilter(f.edit, QFocusEvent(QEvent.FocusOut))
    assert f.edit.text() == os.path.basename(full)
    f.edit.setText("/somewhere/else.pdf")                         # typed or pasted: that is the path now
    assert f.path == "/somewhere/else.pdf"
    f.restore()
    assert f.path == full and f.edit.text() == os.path.basename(full)


def test_undo_beside_deleted(editor):
    """106.1 (the owner): no Undo at the bottom any more – the toolbar's Undo is the one place; "Deleted." is said
    briefly and fades; the Save button shows a dot while the change isn't saved."""
    app, ed = editor
    before = [b.text for b in __import__("udp.pdf_edit", fromlist=["x"]).text_blocks(ed.session.doc, 0)]
    ed._select(_para(ed), apply=False)
    _pump(app, 0.2)
    ed._delete_selection()
    _pump(app, 0.2)
    assert ed.result.msg.text() == "Deleted." and ed.result.msg._fade.isActive()
    assert getattr(ed, "undo_now_b", None) is None or not ed.undo_now_b.isVisible()
    assert ed.save_b.text() == "Save •" and ed.undo_b.isEnabled()
    ed.undo_b.click()
    _pump(app, 0.3)
    from udp import pdf_edit as pe
    assert [b.text for b in pe.text_blocks(ed.session.doc, 0)] == before
    assert ed.result.msg.text() == "Undone." and ed.save_b.text() == "Save"
    ed.result.msg.setText("Couldn't save: the disk is full")       # (other messages stay as they are)
    assert ed.result.msg.text() == "Couldn't save: the disk is full" and not ed.result.msg._fade.isActive()


# ------------------------------------------------------------------ 3. background boxes in a folded group
def test_background_boxes_sit_in_a_folded_group_at_the_bottom(editor):
    app, ed = editor
    ed.s.pdf_background_open = False
    ed._toggle_objects(True)
    _pump(app, 0.4)
    lst = ed.obj_list
    rows = [lst.item(i) for i in range(lst.count())]
    groups = [r for r in rows if r.data(ed.ROLE_GROUP)]
    assert len(groups) == 1 and groups[0].text().startswith("Background boxes (")
    g = lst.row(groups[0])
    assert all(not r.isHidden() and r.data(ed.ROLE_GROUP) is None for r in rows[:g])      # real things on top
    assert rows[:g] and all(r.isHidden() for r in rows[g + 1:])                         # boxes folded away
    ed._object_row_clicked(groups[0])                             # open the group
    assert all(not r.isHidden() for r in rows[g + 1:]) and ed.s.pdf_background_open
    ed._object_row_clicked(groups[0])
    assert all(r.isHidden() for r in rows[g + 1:])
    # a background box picked on the page: its group opens and it is selected in the list
    shadow = ed._objs[rows[g + 1].data(0x0100)]
    ed._select(shadow, apply=False)
    _pump(app, 0.2)
    assert not rows[g + 1].isHidden() and rows[g + 1].isSelected()
    # picking a row in the list selects that thing on the page
    first = rows[0]
    lst.clearSelection()
    first.setSelected(True)
    _pump(app, 0.2)
    assert ed.sel is not None and ed._key(ed.sel) == ed._key(ed._objs[first.data(0x0100)])


# ------------------------------------------------------------------ 4. raised and lowered letters
def _story(html: str) -> fitz.Document:
    st = fitz.Story(html=html)
    buf = io.BytesIO()
    w = fitz.DocumentWriter(buf)
    dev = w.begin_page(fitz.paper_rect("a4"))
    st.place(fitz.Rect(50, 50, 500, 400))
    st.draw(dev)
    w.end_page()
    w.close()
    return fitz.open("pdf", buf.getvalue())


def _runs(doc):
    return [(s["text"], round(s["size"], 1), round(s["origin"][1], 1)) for b in doc[0].get_text("dict")["blocks"]
            for ln in b["lines"] for s in ln["spans"] if s["text"].strip()]


def _word_pdf() -> fitz.Document:
    """Like Word / a court's PDF: the raised "st" written as a piece of its own; a small line under it and a lone
    footnote number further right that are NOT part of the line."""
    doc = fitz.open()
    pg = doc.new_page()
    f = fitz.Font("helv")
    x, y = 72.0, 100.0
    pg.insert_text((x, y), "Hearing on the 21", fontsize=12)
    x += f.text_length("Hearing on the 21", 12)
    pg.insert_text((x, y - 4), "st", fontsize=8)
    x += f.text_length("st", 8)
    pg.insert_text((x, y), " of June 2026 at 10 am.", fontsize=12)
    pg.insert_text((72, y + 14), "Small note below", fontsize=8)
    pg.insert_text((400, y - 4), "9", fontsize=8)
    return doc


def test_raised_letters_join_their_line_and_nothing_else_does():
    from udp import pdf_edit as pe
    doc = _word_pdf()
    texts = sorted(b.text for b in pe.text_blocks(doc, 0))
    assert texts == sorted(["Hearing on the 21st of June 2026 at 10 am.", "Small note below", "9"])
    line = next(b for b in pe.text_blocks(doc, 0) if b.text.startswith("Hearing"))
    assert line.sizes == (12.0,)                                  # (no "several sizes" warning for 1st)
    doc = _story('<p style="font-family:serif;font-size:12pt">Order of the 1<sup>st</sup> of June: H<sub>2</sub>O '
                 'and x<sup>2</sup>.</p>')
    assert [b.text for b in pe.text_blocks(doc, 0)] == ["Order of the 1st of June: H2O and x2."]


def test_a_changed_word_keeps_1st_raised_and_whole():
    from udp import pdf_edit as pe
    doc = _word_pdf()
    b = next(x for x in pe.text_blocks(doc, 0) if "June" in x.text)
    pe.replace_text(doc, b, b.text.replace("June", "July"))
    runs = _runs(doc)
    assert ("st", 8.0, 96.0) in runs and ("Hearing on the 21", 12.0, 100.0) in runs
    assert any(t.startswith(" of July") and base == 100.0 for t, _s, base in runs)
    assert "Small note below" in [t for t, _s, _b in runs] and "9" in [t for t, _s, _b in runs]


def test_rewritten_text_keeps_raised_and_lowered_letters():
    from udp import pdf_edit as pe
    doc = _word_pdf()
    b = next(x for x in pe.text_blocks(doc, 0) if "June" in x.text)
    pe.replace_text(doc, b, "Hearing on the 21st of July 2026 at 10 am, in the High Court at Calcutta, before the "
                            "Bench of two judges who will hear it.")            # (longer: laid out again, wraps)
    runs = _runs(doc)
    st = next(r for r in runs if r[0] == "st")
    main = next(r for r in runs if r[0].startswith("Hearing on the 21"))
    assert st[2] < main[2] - 2 and st[1] < 0.8 * main[1]          # still raised and small
    doc = _story('<p style="font-family:serif;font-size:12pt">Water is H<sub>2</sub>O, said on the 1<sup>st</sup>.'
                 '</p>')
    b = pe.text_blocks(doc, 0)[0]
    pe.replace_text(doc, b, b.text, family="Arial", size=12)       # another font: the whole text written again
    runs = _runs(doc)
    two = next(r for r in runs if r[0] == "2")
    st = next(r for r in runs if r[0] == "st")
    base = next(r for r in runs if r[0].startswith("Water is H"))[2]
    assert two[2] > base + 1 and st[2] < base - 2                  # lowered and raised again


def test_typed_letters_follow_the_raised_piece_only_inside_it():
    from udp import pdf_edit as pe
    marks = ["", "", "sup", "sup", "", ""]                       # "21st x"
    assert pe._carry_marks("21st x", marks, "22nd x") == ["", "", "sup", "sup", "", ""]          # 1st → 2nd
    assert pe._carry_marks("21st x", marks, "21st of x")[4:7] == ["", "", ""]                    # typed after
    assert pe._carry_marks("H2O", ["", "sub", ""], "H2O2")[3] == ""
    assert pe.runs6([("a", True, False, False, False)]) == [("a", True, False, False, False, "")]
