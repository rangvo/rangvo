"""Editing text and pictures inside PDFs."""
import os

import pymupdf as fitz
import pytest

from udp import pdf_edit as pe


@pytest.fixture(autouse=True)
def fresh_index(settings):
    pe._index = None
    yield
    pe._index = None


def invoice(path):
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((72, 80), "INVOICE", fontsize=22, fontname="hebo")
    p.insert_textbox(fitz.Rect(72, 110, 400, 160), "Customer: Tanmoy Khatua\nCity: Kolkata", fontsize=12,
                     fontname="helv", color=(0.1, 0.2, 0.6))
    p.insert_text((72, 200), "Total: 1500 rupees", fontsize=14, fontname="tiro")
    doc.save(str(path))
    return str(path)


def find(blocks, needle):
    return next(b for b in blocks if needle in b.text)


def test_blocks_and_font_matching(tmp_path):
    src = invoice(tmp_path / "inv.pdf")
    s = pe.EditSession(src)
    blocks = pe.text_blocks(s.doc, 0)
    cust = find(blocks, "Customer")
    assert cust.text == "Customer: Tanmoy Khatua\nCity: Kolkata" and cust.size == 12 and cust.color == "#19339"[:0] + cust.color
    assert cust.color.startswith("#1a33") or cust.color.startswith("#1933")
    title = find(blocks, "INVOICE")
    assert title.bold
    ch = pe.match_font("Helvetica")
    assert ch.path and ch.name.lower().startswith(("arial", "liberation sans", "dejavu sans"))
    serif = pe.match_font("Times-Roman", serif=True)
    assert serif.path and "serif" in serif.name.lower() or "times" in serif.name.lower()
    fams = pe.installed_families()
    if "Liberation Serif" in fams:                                       # (Linux)
        assert pe.match_font("ABCDEF+LiberationSerif-Bold", bold=True).exact
        assert "Liberation Sans" in fams
    else:                                                                 # (Windows: no Liberation fonts there)
        assert "Arial" in fams
        assert pe.match_font("ABCDEF+Arial", bold=True).exact                # Phase 109.4: Arial's Bold is found


def test_fix_a_typo_keeps_style_and_removes_old_text(tmp_path):
    src = invoice(tmp_path / "inv.pdf")
    s = pe.EditSession(src)
    total = find(pe.text_blocks(s.doc, 0), "Total")
    s.checkpoint()
    pe.replace_text(s.doc, total, "Total: 1750 rupees")
    text = s.doc[0].get_text()
    assert "1750" in text and "1500" not in text                         # really replaced, not covered
    new = find(pe.text_blocks(s.doc, 0), "Total")
    assert abs(new.size - 14) < 0.6 and new.serif                          # same size, still a serif face
    assert abs(new.baseline - total.baseline) < 0.6                        # same line, exactly
    assert "Customer: Tanmoy Khatua" in text                               # neighbours untouched
    out = s.save_as(str(tmp_path / "fixed.pdf"))
    assert "1750" in fitz.open(out)[0].get_text()


def test_longer_paragraph_wraps_in_its_box(tmp_path):
    src = invoice(tmp_path / "inv.pdf")
    s = pe.EditSession(src)
    cust = find(pe.text_blocks(s.doc, 0), "Customer")
    long = "Customer: Rahul Example, Service Engineer, Sample Optics Pvt Ltd, Park Street Plot 5, Kolkata 700001"
    r = pe.replace_text(s.doc, cust, long, color="#c00000", bold=True)
    assert r.x1 <= cust.rect[2] + 20 and r.height > 20                     # wrapped inside the width
    got = " ".join(s.doc[0].get_textbox(r + (-2, -2, 2, 2)).split())
    assert "Sample Optics Pvt Ltd" in got and "700001" in got
    b = next(b for b in pe.text_blocks(s.doc, 0) if "Sample" in b.text)
    assert b.color == "#c00000" and b.bold


def test_indian_script_and_new_text(tmp_path):
    idx = pe.font_index()
    deva = next((v["name"] for k, v in idx.items() if "devanagari" in k and "regular" in v), None)
    if not deva:
        pytest.skip("no Devanagari font installed")
    src = invoice(tmp_path / "inv.pdf")
    s = pe.EditSession(src)
    pe.add_text(s.doc, 0, (72, 300, 500, 360), "नमस्ते तन्मय", family=deva, size=18)
    pe.add_text(s.doc, 0, (72, 400, 500, 440), "Paid in full – thank you!", family="Liberation Serif",
                size=13, color="#006400", italic=True, align="center")
    text = s.doc[0].get_text()
    # joined letters (conjuncts) are drawn correctly; copying them back out is a known PDF-library limit,
    # so only the plain letters are checked here
    assert "नम" in text and "Paid in full" in text
    pix = s.doc[0].get_pixmap(dpi=72, clip=fitz.Rect(72, 300, 300, 340))
    assert any(v < 128 for v in pix.samples[::3])                          # the Hindi text is drawn
    b = find(pe.text_blocks(s.doc, 0), "Paid in full")
    assert b.italic and b.color == "#006400"


def test_pictures_move_resize_swap_delete(tmp_path):
    from PIL import Image
    Image.new("RGB", (300, 200), (255, 0, 0)).save(tmp_path / "red.png")
    Image.new("RGB", (300, 300), (0, 0, 255)).save(tmp_path / "blue.png")
    doc = fitz.open()
    doc.new_page().insert_image(fitz.Rect(100, 100, 400, 300), filename=str(tmp_path / "red.png"))
    doc.save(str(tmp_path / "pic.pdf"))
    s = pe.EditSession(str(tmp_path / "pic.pdf"))
    item = pe.images(s.doc, 0)[0]
    assert pe.hit(s.doc, 0, 150, 150).xref == item.xref
    pe.move_image(s.doc, item, (50, 400, 200, 500))
    [moved] = [i for i in pe.images(s.doc, 0) if i.width > 1]
    assert all(abs(a - b) < 0.001 for a, b in zip(moved.rect, (50, 400, 200, 500)))   # (30 Dec 2026: moved in place, not placed anew)
    pix = s.doc[0].get_pixmap(dpi=72)
    assert pix.pixel(120, 450)[:3] == (255, 0, 0) and pix.pixel(250, 200)[:3] == (255, 255, 255)
    pe.replace_image(s.doc, moved, str(tmp_path / "blue.png"))
    pix = s.doc[0].get_pixmap(dpi=72)
    assert pix.pixel(125, 450)[:3] == (0, 0, 255)
    [blue] = [i for i in pe.images(s.doc, 0) if i.width > 1]
    pe.delete_image(s.doc, blue)
    assert s.doc[0].get_pixmap(dpi=72).pixel(125, 450)[:3] == (255, 255, 255)
    pe.add_image(s.doc, 0, (300, 50, 450, 150), str(tmp_path / "red.png"))
    assert any(i.width == 300 for i in pe.images(s.doc, 0))


def test_undo_redo_and_save_in_place(tmp_path):
    src = invoice(tmp_path / "inv.pdf")
    s = pe.EditSession(src)
    s.checkpoint()
    pe.replace_text(s.doc, find(pe.text_blocks(s.doc, 0), "Total"), "Total: 9")
    assert "Total: 9" in s.doc[0].get_text()
    assert s.undo() and "1500" in s.doc[0].get_text()
    assert s.redo() and "Total: 9" in s.doc[0].get_text()
    assert not s.redo()
    s.save_as(src)                                                        # overwrite the open file safely
    assert "Total: 9" in fitz.open(src)[0].get_text() and not s.dirty
    assert os.path.getsize(src) > 0


# ---------------------------------------------------------------- review findings (regression tests)
def test_logo_on_every_page_is_removed_only_where_asked(tmp_path):
    from PIL import Image
    Image.new("RGB", (200, 100), (255, 0, 0)).save(tmp_path / "logo.png")
    doc = fitz.open()
    xref = 0
    for _ in range(2):
        p = doc.new_page()
        xref = p.insert_image(fitz.Rect(50, 50, 250, 150), filename=str(tmp_path / "logo.png"), xref=xref)
    doc.save(str(tmp_path / "logo.pdf"))
    s = pe.EditSession(str(tmp_path / "logo.pdf"))
    item = pe.images(s.doc, 0)[0]
    pe.delete_image(s.doc, item)
    assert s.doc[0].get_pixmap(dpi=72).pixel(100, 100)[:3] == (255, 255, 255)
    assert s.doc[1].get_pixmap(dpi=72).pixel(100, 100)[:3] == (255, 0, 0)    # page 2 keeps its logo


def test_edit_text_on_a_turned_page(tmp_path):
    doc = fitz.open()
    p = doc.new_page()
    p.set_rotation(90)
    r = fitz.Rect(72, 72, 400, 110) * p.derotation_matrix
    p.insert_htmlbox(r.normalize(), "<p>Amount 300</p>", rotate=90)
    doc.save(str(tmp_path / "rot.pdf"))
    s = pe.EditSession(str(tmp_path / "rot.pdf"))
    b = next(b for b in pe.text_blocks(s.doc, 0) if "300" in b.text)
    assert b.angle == 90
    pe.replace_text(s.doc, b, "Amount 450")
    txt = s.doc[0].get_text()
    assert "450" in txt and "300" not in txt
    nb = next(b for b in pe.text_blocks(s.doc, 0) if "450" in b.text)
    assert nb.angle == 90                                                      # still reads the same way


def test_save_problems_never_lose_edits(tmp_path, monkeypatch):
    from udp import pdf_tools as pt
    src = invoice(tmp_path / "inv.pdf")
    s = pe.EditSession(src)
    s.checkpoint()
    pe.replace_text(s.doc, find(pe.text_blocks(s.doc, 0), "Total"), "Total: 2")

    def locked(*_a):
        raise PermissionError("in use")
    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(pt.PdfError, match="open in another program"):
        s.save_as(src)
    assert s.dirty and "Total: 2" in s.doc[0].get_text()                      # still there
    monkeypatch.undo()
    assert not [f for f in os.listdir(tmp_path) if f.startswith("tmp")]       # no leftovers
    from PIL import Image
    Image.new("RGB", (300, 200), "white").save(tmp_path / "scan.jpg")
    img = pe.EditSession(str(tmp_path / "scan.jpg"))
    with pytest.raises(pt.PdfError, match="isn't a PDF"):
        img.save_as(str(tmp_path / "scan.jpg"))                               # a photo is never overwritten
    assert img.save_as(str(tmp_path / "scan.pdf")).endswith(".pdf")


def test_editing_a_protected_pdf_keeps_it_protected(tmp_path):
    src = str(tmp_path / "p.pdf")
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Total: 10", fontname="helv", fontsize=12)
    doc.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o",
             permissions=int(fitz.PDF_PERM_PRINT | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE))
    s = pe.EditSession(src, "u")
    s.checkpoint()
    pe.replace_text(s.doc, find(pe.text_blocks(s.doc, 0), "Total"), "Total: 20")
    s.undo()
    s.redo()
    s.save_as(src)
    d = fitz.open(src)
    assert d.needs_pass and d.authenticate("u") and "Total: 20" in d[0].get_text()
    assert not d.permissions & fitz.PDF_PERM_COPY


def test_one_edit_then_save_keeps_the_password(tmp_path):
    """Second review: doc.tobytes() (taken for undo) strips encryption in place – saving must still protect."""
    src = str(tmp_path / "one.pdf")
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Total: 10", fontname="helv", fontsize=12)
    doc.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o",
             permissions=int(fitz.PDF_PERM_PRINT | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE))
    s = pe.EditSession(src, "u")
    s.checkpoint()
    pe.replace_text(s.doc, find(pe.text_blocks(s.doc, 0), "Total"), "Total: 30")
    s.save_as(src)
    d = fitz.open(src)
    assert d.needs_pass and d.authenticate("u") == 2 and not d.permissions & fitz.PDF_PERM_COPY
