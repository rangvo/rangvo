"""Phase 76: PDF review and signing – comments and mark-up (as real PDF annotations, with author, replies, Done, a
summary), stamps, Fill & sign (text, the date, marks, a signature – written into the page or kept movable; Hindi /
Bengali shaped), saved signatures, bookmarks, links, attachments, layers, properties – and the three new tools."""
import io
import os

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw

from udp import pdf_review as pr

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)

Y = pr.COLORS["Yellow"]


def _doc(pages=3):
    d = fitz.open()
    for i in range(pages):
        p = d.new_page()
        p.insert_text((72, 100), f"Chapter {i + 1}: The quick brown fox jumps over the lazy dog.", fontsize=12)
        p.insert_text((72, 130), "Name: ______________________   Date: ____________", fontsize=12)
    return d


# ------------------------------------------------------------------ comments
def test_every_kind_of_comment_is_a_real_annotation_with_its_author(tmp_path):
    d = _doc()
    p = d[0]
    assert pr.add_markup(p, (70, 85, 300, 105), "highlight", Y, "Tanmoy") is not None
    assert pr.add_markup(p, (70, 300, 300, 320), "underline", Y, "T") is None       # (no words there)
    n = pr.add_note(p, (420, 95), "Check this figure", Y, "Tanmoy")
    pr.add_textbox(p, (72, 150, 300, 190), "Please rewrite", pr.COLORS["Blue"], "Tanmoy")
    pr.add_shape(p, (72, 200, 200, 260), "rect", pr.COLORS["Red"], "Ria")
    pr.add_shape(p, (220, 200, 320, 260), "ellipse", pr.COLORS["Red"], "Ria")
    pr.add_line(p, (72, 300), (250, 330), pr.COLORS["Red"], "Ria", arrow=True)
    pr.add_line(p, (72, 340), (250, 340), pr.COLORS["Red"], "Ria")
    pr.add_ink(p, [[(80, 400), (100, 420), (140, 390)]], pr.COLORS["Blue"], "Ria")
    pr.add_stamp(p, (350, 400, 350, 400), "Approved", "Tanmoy")
    nx = n.xref
    del n, p
    pr.reply(d, 0, nx, "Updated the figure", "Ria")
    pr.set_done(d, 0, nx, True)
    out = str(tmp_path / "c.pdf")
    d.save(out)
    got = pr.comments(fitz.open(out))
    kinds = [c.kind for c in got]
    assert kinds == ["highlight", "note", "textbox", "rect", "ellipse", "arrow", "line", "ink", "stamp"]
    note = got[1]
    assert note.author == "Tanmoy" and note.text == "Check this figure" and note.done and note.date
    assert [(r.author, r.text) for r in note.replies] == [("Ria", "Updated the figure")]
    page0 = fitz.open(out)[0]                                   # (an annotation lives as long as its page object)
    hl = page0.first_annot
    assert hl.type[1] == "Highlight" and len(hl.vertices) == 4      # (one band for the line, not a box per word)


def test_edit_move_delete_and_find_a_comment():
    d = _doc()
    a = pr.add_shape(d[0], (100, 200, 200, 260), "rect", Y, "T")
    xref = a.xref
    del a
    assert pr.at(d, 0, 101, 201) == xref and pr.at(d, 0, 500, 700) is None
    pr.set_text(d, 0, xref, "Wrong figure")
    pr.move(d, 0, xref, (300, 300, 400, 360))
    c = pr.comments(d)[0]
    assert c.text == "Wrong figure" and fitz.Rect(c.rect).x0 == pytest.approx(300, abs=2)
    pr.reply(d, 0, xref, "ok", "R")
    pr.delete(d, 0, xref)
    assert pr.comments(d) == [] and list(d[0].annots()) == []        # (its reply went with it)
    hl = pr.add_markup(d[0], (70, 85, 300, 105), "highlight", Y)
    hx = hl.xref
    del hl
    with pytest.raises(pr.ReviewError):
        pr.move(d, 0, hx, (0, 0, 10, 10))                           # mark-up stays on its words


def test_stamps_and_the_summary(tmp_path):
    png = pr.stamp_png("Confidential", (0.8, 0.1, 0.1), "07 Nov 2026 · Tanmoy")
    im = Image.open(io.BytesIO(png))
    assert im.mode == "RGBA" and im.getpixel((0, 0))[3] == 0          # transparent around the frame
    d = _doc()
    pr.add_stamp(d[0], (100, 100, 400, 400), "Draft")                  # (a box: kept in proportion inside it)
    p0 = d[0]
    r = p0.first_annot.rect
    assert r.width <= 300.5 and r.height < r.width
    pr.add_note(d[1], (100, 100), "Second page note", Y, "Ria")
    out = pr.summary(d, str(tmp_path / "s.pdf"), "doc.pdf")
    text = fitz.open(out)[0].get_text()
    assert "Comments" in text and "Page 2" in text and "Second page note" in text
    txt = pr.summary(d, str(tmp_path / "s.txt"), "doc.pdf")
    assert "Page 1 · Stamp" in open(txt, encoding="utf-8").read()


def test_save_into_the_same_file_and_save_as(tmp_path):
    src = str(tmp_path / "a.pdf")
    _doc().save(src)
    d = fitz.open(src)                                     # opened from the file: saved incrementally
    pr.add_note(d[0], (100, 100), "one", Y)
    size0 = os.path.getsize(src)
    d = pr.save(d, src)
    with fitz.open(src) as chk:                            # (Phase 109.4: every copy that holds the file is closed
        assert os.path.getsize(src) > size0 and len(pr.comments(chk)) == 1   # before it is replaced – Windows
    d.close()                                              #  can't replace a file that is open: WinError 5)
    with open(src, "rb") as f:
        m = fitz.open("pdf", f.read())                     # opened from memory (as PDF Tools do): replaced
    pr.add_note(m[0], (150, 100), "two", Y)
    m = pr.save(m, src)
    with fitz.open(src) as chk:
        assert len(pr.comments(chk)) == 2
    other = str(tmp_path / "b.pdf")
    pr.save(m, src, other)
    assert len(pr.comments(fitz.open(other))) == 2


# ------------------------------------------------------------------ Fill & sign
def test_fill_and_sign_written_into_the_page_or_kept_movable():
    d = _doc()
    sig = pr.stamp_png("T. Khatua", (0.05, 0.1, 0.45))
    items = [pr.Item(0, "text", pr.default_rect("text", 120, 128, text="Tanmoy Khatua"), "Tanmoy Khatua"),
             pr.Item(0, "date", pr.default_rect("date", 330, 128, text="07/11/2026"), "07/11/2026"),
             pr.Item(0, "check", pr.default_rect("check", 100, 200)),
             pr.Item(0, "cross", pr.default_rect("cross", 130, 200)),
             pr.Item(0, "dot", pr.default_rect("dot", 160, 200)),
             pr.Item(0, "signature", pr.default_rect("signature", 100, 300, png=sig), png=sig)]
    assert pr.place(d, items, flatten=True) == 6
    page = d[0]
    assert "Tanmoy Khatua" in page.get_text() and "07/11/2026" in page.get_text()
    assert len(page.get_images()) == 1 and not list(page.annots())   # (written into the page)
    assert len(page.get_drawings()) >= 3                              # ✓ ✗ ●
    d2 = _doc()
    assert pr.place(d2, items, flatten=False) == 6
    kinds = sorted(a.type[1] for a in d2[0].annots())
    assert kinds.count("FreeText") == 5 and kinds.count("Stamp") == 1  # (still movable)
    assert pr.place(d, [pr.Item(0, "signature", (0, 0, 10, 10))]) == 0  # (no picture: nothing)


def test_hindi_and_bengali_are_shaped():
    d = _doc(1)
    pr.place(d, [pr.Item(0, "text", (72, 200, 300, 214), "তন্ময় খাটুয়া"),
                 pr.Item(0, "text", (72, 240, 300, 254), "क्षत्रिय")])
    fonts = {f[3].split("+")[-1] for f in d[0].get_fonts()}
    assert any("Bengali" in f for f in fonts) and any("Devanagari" in f for f in fonts)
    pix = d[0].get_pixmap(clip=fitz.Rect(70, 195, 300, 260), dpi=100)
    assert min(pix.samples) < 100                                     # (the words are drawn)


def test_signatures_kept_and_a_photo_of_one_cleaned(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    from udp import paths
    if hasattr(paths.data_dir, "cache_clear"):
        paths.data_dir.cache_clear()
    assert pr.saved_signature() == b""
    pr.save_signature(b"\x89PNG-test", "initials")
    assert pr.saved_signature("initials") == b"\x89PNG-test"
    pr.forget_signature("initials")
    assert pr.saved_signature("initials") == b""
    im = Image.new("RGB", (600, 300), (232, 229, 220))                # greyish paper, a dark stroke
    ImageDraw.Draw(im).line((50, 200, 300, 80, 550, 220), fill=(20, 20, 30), width=8)
    b = io.BytesIO()
    im.save(b, "JPEG")
    out = Image.open(io.BytesIO(pr.clean_signature_picture(b.getvalue())))
    assert out.mode == "RGBA" and out.getpixel((0, 0))[3] == 0 and out.size[0] < 600
    blank = io.BytesIO()
    Image.new("RGB", (300, 200), (240, 240, 240)).save(blank, "PNG")
    with pytest.raises(pr.ReviewError):
        pr.clean_signature_picture(blank.getvalue())


# ------------------------------------------------------------------ bookmarks, links, attachments, layers, properties
def test_bookmarks_links_attachments_layers_properties(tmp_path):
    d = _doc()
    pr.set_bookmarks(d, [[1, "One", 1], [3, "Too deep", 2], [1, "Three", 9]])
    assert pr.bookmarks(d) == [[1, "One", 1], [2, "Too deep", 2], [1, "Three", 3]]    # (made valid)
    keep = d[0]                                                # (a page held elsewhere: the list is still right)
    pr.add_link(d, 0, (72, 85, 300, 105), "www.example.org")
    pr.add_link(d, 0, (72, 500, 200, 520), "3")
    with pytest.raises(pr.ReviewError):
        pr.add_link(d, 0, (10, 10, 20, 20), "99")
    with pytest.raises(pr.ReviewError):
        pr.add_link(d, 0, (10, 10, 20, 20), "javascript:alert(1)")
    ls = pr.links(d, 0)
    assert [(x["kind"], x["uri"], x["page"]) for x in ls] == [("web", "https://www.example.org", -1), ("page", "", 2)]
    pr.delete_link(d, 0, ls[0]["xref"])
    assert [x["kind"] for x in pr.links(d, 0)] == ["page"]
    del keep
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    assert pr.attach(d, str(f), "my notes") == "notes.txt" and pr.attach(d, str(f)) == "notes (2).txt"
    assert [a["name"] for a in pr.attachments(d)] == ["notes.txt", "notes (2).txt"]
    pr.save_attachment(d, "notes.txt", str(tmp_path / "back.txt"))
    assert (tmp_path / "back.txt").read_text() == "hello"
    pr.remove_attachment(d, "notes (2).txt")
    on = d.add_ocg("Watermark", on=True)
    off = d.add_ocg("Notes", on=True)
    pr.set_layers(d, [on], [off])
    assert {x["name"]: x["on"] for x in pr.layers(d)} == {"Watermark": True, "Notes": False}
    pr.set_properties(d, {"title": "Report", "author": "Tanmoy"}, layout="TwoPageRight", mode="UseOutlines")
    out = str(tmp_path / "p.pdf")
    d.save(out)
    p = pr.properties(fitz.open(out))
    assert p["title"] == "Report" and p["author"] == "Tanmoy" and p["layout"] == "TwoPageRight"
    assert p["mode"] == "UseAttachments" and p["pages"] == 3 and p["fonts"]   # (with attachments the PDF
    plain = _doc(1)                                                             #  library always opens them)
    pr.set_properties(plain, {}, mode="UseOutlines")
    assert fitz.open("pdf", plain.tobytes()).pagemode == "UseOutlines"


# ------------------------------------------------------------------ the three tools
def _tools(app, tmp_path):  # noqa: F811
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    s = config.Settings()
    s.display_name = "Tanmoy"
    page = PdfToolsPage(s)
    page.resize(1400, 820)
    page.show()
    pump(app, 0.2)
    src = str(tmp_path / "t.pdf")
    _doc().save(src)
    return page, src


def test_comment_tool(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QInputDialog  # noqa: F401
    from udp.gui import spell_ui
    page, src = _tools(app, tmp_path)
    rv = page.show_tool("review")
    rv.open_path(src)
    pump(app, 0.2)
    assert rv.author.text() == "Tanmoy"
    rv.set_mode("highlight")
    # (30 Dec 2026, corrected: marks follow the lines of the text, no box any more)
    assert rv.view.canvas.mode == "words" and rv.buttons["highlight"].isChecked()
    rv._words_drawn(rv._words_of(fitz.Point(72, 95), fitz.Point(300, 95)))
    monkeypatch.setattr(spell_ui, "ask_text", lambda *a, **k: ("Look here", True))   # (Phase 91: spelling)
    rv.set_mode("note")
    rv._clicked(420, 95)
    rv.set_mode("arrow")
    assert rv.view.canvas.mode == "line"
    rv._line(fitz.Point(300, 300), fitz.Point(200, 250))
    rv.set_mode("ink")
    rv._stroke([fitz.Point(80, 450), fitz.Point(100, 470), fitz.Point(150, 440)])
    rv._stamp_mode("Approved")
    rv._drawn(fitz.Rect(350, 400, 350, 400))
    assert rv.tree.topLevelItemCount() == 5 and rv.dirty
    rv.set_mode("select")
    rv._clicked(352, 402)                                     # the stamp: selected, movable
    assert rv.sel_xref and rv.view.canvas.movable
    rv._moved(fitz.Rect(100, 600, 250, 640))
    rv.tree.setCurrentItem(rv.tree.topLevelItem(1))
    rv._reply()
    rv._toggle_done()
    assert rv.tree.topLevelItem(1).text(1).startswith("✓") and rv.tree.topLevelItem(1).childCount() == 1
    assert rv.save() and not rv.dirty
    got = pr.comments(fitz.open(src))
    assert len(got) == 5 and got[1].done and got[1].replies and got[1].author == "Tanmoy"
    page.close()


def test_fill_sign_tool(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QInputDialog  # noqa: F401
    from udp.gui import spell_ui
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    page, src = _tools(app, tmp_path)
    fs = page.show_tool("fillsign")
    fs.open_path(src)
    monkeypatch.setattr(spell_ui, "ask_text", lambda *a, **k: ("Tanmoy Khatua", True))
    fs.set_mode("text")
    fs._clicked(120, 128)
    fs.set_mode("date")
    fs._clicked(330, 128)
    fs.set_mode("check")
    fs._clicked(100, 200)
    pr.save_signature(pr.stamp_png("Sig", (0.05, 0.1, 0.45)), "signature")
    fs.set_mode("signature")
    fs._clicked(100, 300)
    assert fs.list.count() == 4
    fs.set_mode("select")
    fs._clicked(105, 300)
    assert fs.sel == 3 and fs.view.canvas.movable
    fs._moved(fitz.Rect(300, 600, 450, 650))
    assert fitz.Rect(fs.items[3].rect).x0 == pytest.approx(300)
    fs._remove()
    assert fs.list.count() == 3
    assert fs.save()
    out = src.replace(".pdf", "_signed.pdf")
    text = fitz.open(out)[0].get_text()
    assert "Tanmoy Khatua" in text and fs.list.count() == 0
    assert not list(fitz.open(src)[0].get_drawings()) or "Tanmoy" not in fitz.open(src)[0].get_text()   # original kept
    page.close()


def test_signature_dialog_draw_and_type(app):  # noqa: F811
    from PySide6.QtCore import QPointF

    from udp.gui.pdf_review import SignatureDialog, typed_png
    dlg = SignatureDialog("signature", "Tanmoy Khatua")
    dlg.pad.strokes = [[QPointF(20, 100), QPointF(120, 40), QPointF(220, 110), QPointF(320, 60)]]
    png = dlg.pad.png()
    im = Image.open(io.BytesIO(png))
    assert im.mode == "RGBA" and im.size[0] > 200 and im.getpixel((0, 0))[3] == 0
    assert dlg.typed.text() == "Tanmoy Khatua"
    assert SignatureDialog("initials", "Tanmoy Khatua").typed.text() == "TK"
    assert Image.open(io.BytesIO(typed_png("Tanmoy", dlg.font.currentText()))).size[0] > 50
    dlg.close()


def test_docinfo_tool(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QInputDialog
    page, src = _tools(app, tmp_path)
    d = fitz.open(src)
    d.set_toc([[1, "Chapter 1", 1], [1, "Chapter 2", 2], [1, "Chapter 3", 3]])
    d.save(src + ".tmp")
    d.close()
    os.replace(src + ".tmp", src)
    di = page.show_tool("docinfo")
    di.open_path(src)
    pump(app, 0.2)
    assert di.bm.topLevelItemCount() == 3 and [di.tabs.tabText(i) for i in range(5)] == \
        ["Bookmarks", "Links", "Files", "Layers", "Details"]
    di.bm.setCurrentItem(di.bm.topLevelItem(2))
    di._bm_level(1)                                       # Chapter 3 under Chapter 2
    assert di.toc[2][0] == 2 and di.bm.topLevelItemCount() == 2
    di.bm.setCurrentItem(di.bm.topLevelItem(1))
    di._bm_move(-1)                                       # Chapter 2 (with Chapter 3) before Chapter 1
    assert [t[1] for t in di.toc] == ["Chapter 2", "Chapter 3", "Chapter 1"]
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("https://example.org", True)))
    di.link_b.setChecked(True)
    di._link_drawn(fitz.Rect(72, 85, 300, 105))
    assert di.links.count() == 1 and di.view.canvas.mode == "click"
    di.prop["author"].setText("Tanmoy")
    di._prop_edited()
    assert di.save()
    got = fitz.open(src)
    assert [t[1] for t in got.get_toc()] == ["Chapter 2", "Chapter 3", "Chapter 1"]
    assert got.metadata["author"] == "Tanmoy" and pr.links(got, 0)[0]["uri"] == "https://example.org"
    page.close()


def test_the_tools_are_in_the_list():
    from udp.gui.pdf_page import CATEGORIES, TOOLS
    keys = [t[0] for t in TOOLS]
    assert {"review", "fillsign", "docinfo"} <= set(keys)
    edit = dict(CATEGORIES)["Edit"]
    assert edit.index("review") < edit.index("fillsign") < edit.index("docinfo")
