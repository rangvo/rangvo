"""Conversions (Word / Excel / PowerPoint / images / web / Office) and OCR, with real files."""
import os
import sys
import shutil

import pymupdf as fitz
import pytest

from udp import pdf_convert as pcv
from udp import pdf_tools as pt


def text_pdf(path, pages):
    doc = fitz.open()
    for t in pages:
        p = doc.new_page()
        p.insert_textbox(fitz.Rect(72, 72, 520, 760), t, fontsize=12)
    doc.save(str(path))
    return str(path)


def table_pdf(path):
    doc = fitz.open()
    p = doc.new_page()
    rows = [["Item", "Qty", "Price"], ["Pen", "10", "5.50"], ["Notebook", "3", "120"], ["Bag", "1", "1,499"]]
    x0, y0, cw, rh = 72, 100, 150, 24
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            rect = fitz.Rect(x0 + c * cw, y0 + r * rh, x0 + (c + 1) * cw, y0 + (r + 1) * rh)
            p.draw_rect(rect, color=(0, 0, 0), width=0.8)
            p.insert_text((rect.x0 + 4, rect.y1 - 7), val, fontsize=11)
    p.insert_text((72, 80), "Invoice 42", fontsize=16)
    doc.save(str(path))
    return str(path)


def test_pdf_to_word(tmp_path):
    from docx import Document
    src = text_pdf(tmp_path / "letter.pdf", ["Dear Tanmoy,\nThe order has shipped.", "Second page text."])
    out = pcv.pdf_to_docx(src, str(tmp_path / "letter.docx"))
    text = "\n".join(p.text for p in Document(out).paragraphs)
    assert "Dear Tanmoy" in text and "Second page text" in text


def test_pdf_to_excel_real_numbers(tmp_path):
    from openpyxl import load_workbook
    out, n = pcv.pdf_to_xlsx(table_pdf(tmp_path / "invoice.pdf"), str(tmp_path / "invoice.xlsx"))
    assert n == 1
    ws = load_workbook(out)["Page 1"]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    assert rows[0] == ["Item", "Qty", "Price"]
    assert rows[1] == ["Pen", 10, 5.5] and rows[3] == ["Bag", 1, 1499]
    assert ws["A1"].font.bold


def test_pdf_to_powerpoint_editable_and_exact(tmp_path):
    from pptx import Presentation
    src = text_pdf(tmp_path / "deck.pdf", ["Quarterly results\nRevenue up 12%", "Thank you"])
    ed = pcv.pdf_to_pptx(src, str(tmp_path / "deck.pptx"), editable=True)
    prs = Presentation(ed)
    assert len(prs.slides) == 2
    texts = [sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame]
    assert "Quarterly results" in texts and "Revenue up 12%" in texts          # real, editable text
    ex = Presentation(pcv.pdf_to_pptx(src, str(tmp_path / "deck2.pptx"), editable=False))
    assert all(not sh.has_text_frame for sh in ex.slides[0].shapes)


def test_images_to_pdf_upright(tmp_path):
    from PIL import Image
    a = tmp_path / "a.jpg"
    Image.new("RGB", (1200, 800), (10, 120, 200)).save(a, dpi=(300, 300))
    b = tmp_path / "b.png"
    Image.new("RGBA", (400, 900), (0, 0, 0, 0)).save(b)
    out = pcv.images_to_pdf([str(a), str(b)], str(tmp_path / "photos.pdf"))
    d = fitz.open(out)
    assert d.page_count == 2 and abs(d[0].rect.width - 288) < 1               # 1200 px at 300 dpi = 4 in
    a4 = fitz.open(pcv.images_to_pdf([str(a)], str(tmp_path / "a4.pdf"), page_size="a4", margin=36))
    assert a4[0].rect.width > a4[0].rect.height                                # landscape photo, landscape page


@pytest.mark.skipif(not pcv.browser_exe() and not os.path.exists("/opt/pw-browsers"), reason="no Chrome/Edge")
def test_web_page_to_pdf(tmp_path, monkeypatch):
    if sys.platform != "win32":
        # (Phase 99: off Windows the small headless browser – a full Chrome here hangs reaching Google's servers)
        import glob
        found = (sorted(glob.glob("/opt/pw-browsers/chromium_headless_shell-*/*/chrome-headless-shell")) +
                 sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")))      # (the shell first)
        if found:
            monkeypatch.setenv("UDP_BROWSER", found[0])
    html = tmp_path / "page.html"
    html.write_text("<html><body><h1>Hello PDF</h1><p id=x></p><script>document.getElementById('x')"
                    ".textContent='made by JavaScript'</script></body></html>")
    out = pcv.web_to_pdf(str(html), str(tmp_path / "page.pdf"))
    text = fitz.open(out)[0].get_text()
    assert "Hello PDF" in text and "made by JavaScript" in text


@pytest.mark.skipif(not pcv.soffice_exe(), reason="LibreOffice not installed")
def test_office_to_pdf_and_merge_mixed(tmp_path):
    from docx import Document
    d = Document()
    d.add_heading("Office letter", 1)
    d.add_paragraph("Converted by LibreOffice or Microsoft Office.")
    d.save(tmp_path / "letter.docx")
    out = pcv.office_to_pdf(str(tmp_path / "letter.docx"), str(tmp_path / "letter.pdf"))
    assert "Office letter" in fitz.open(out)[0].get_text()
    from PIL import Image
    Image.new("RGB", (600, 400), "white").save(tmp_path / "scan.jpg")
    merged = pcv.any_to_pdf([str(tmp_path / "letter.docx"), str(tmp_path / "scan.jpg"),
                             text_pdf(tmp_path / "t.pdf", ["tail"])], str(tmp_path / "all.pdf"))
    m = fitz.open(merged)
    assert m.page_count == 3 and "Office letter" in m[0].get_text() and "tail" in m[2].get_text()


# ------------------------------------------------------------------ OCR
def scanned_pdf(path, text, rotate=0):
    """A 'scan': the text only exists as pixels."""
    src = fitz.open()
    p = src.new_page()
    p.insert_textbox(fitz.Rect(60, 60, 540, 400), text, fontsize=20)
    pix = p.get_pixmap(dpi=200)
    scan = fitz.open()
    sp = scan.new_page(width=p.rect.width, height=p.rect.height)
    sp.insert_image(sp.rect, stream=pix.tobytes("png"))
    if rotate:
        sp.set_rotation(rotate)
    scan.save(str(path))
    return str(path)


needs_tess = pytest.mark.skipif(not any(os.path.exists(os.path.join(d, "eng.traineddata"))
                                        for d in ["/usr/share/tesseract-ocr/5/tessdata"]),
                                reason="no English language file for OCR")


@needs_tess
def test_ocr_searchable_pdf_keeps_the_look(tmp_path, settings):
    from udp import ocr
    src = scanned_pdf(tmp_path / "scan.pdf", "Invoice number 4711\nTotal amount due 2500 rupees")
    assert not fitz.open(src)[0].get_text().strip()
    out, n = ocr.ocr_pdf(src, str(tmp_path / "searchable.pdf"), ["eng"])
    assert n == 1
    d = fitz.open(out)
    text = d[0].get_text()
    assert "Invoice" in text and "4711" in text and "2500" in text
    assert d[0].search_for("amount")                                     # searchable
    before = fitz.open(src)[0].get_pixmap(dpi=40).samples
    after = d[0].get_pixmap(dpi=40).samples
    assert before == after                                               # looks exactly the same


@needs_tess
def test_ocr_rotated_page_and_only_scans(tmp_path, settings):
    from udp import ocr
    src = scanned_pdf(tmp_path / "rot.pdf", "Rotated scan says hello world", rotate=90)
    out, n = ocr.ocr_pdf(src, str(tmp_path / "rot_ocr.pdf"), ["eng"])
    d = fitz.open(out)
    assert d[0].rotation == 90 and "hello" in d[0].get_text().lower()
    textual = text_pdf(tmp_path / "t.pdf", ["already text"])
    assert ocr.ocr_pdf(textual, str(tmp_path / "t2.pdf"), ["eng"])[1] == 0     # real text pages are skipped


@needs_tess
def test_ocr_to_editable_word(tmp_path, settings):
    from docx import Document
    from udp import ocr
    src = fitz.open()
    p = src.new_page()
    p.insert_text((200, 90), "ANNUAL REPORT", fontsize=30)
    p.insert_textbox(fitz.Rect(60, 140, 540, 400), "Sales grew in every region this year and the team "
                     "opened two new offices.", fontsize=13)
    pix = p.get_pixmap(dpi=200)
    scan = fitz.open()
    scan.new_page(width=p.rect.width, height=p.rect.height).insert_image(p.rect, stream=pix.tobytes("png"))
    scan.save(str(tmp_path / "report.pdf"))
    out = ocr.ocr_to_docx(str(tmp_path / "report.pdf"), str(tmp_path / "report.docx"), ["eng"])
    doc = Document(out)
    paras = [p for p in doc.paragraphs if p.text.strip()]
    assert "ANNUAL" in paras[0].text and paras[0].style.name.startswith("Heading")
    assert any("offices" in p.text for p in paras[1:])


@needs_tess
def test_ocr_photo_image_and_languages(tmp_path, settings):
    from udp import ocr
    src = fitz.open()
    p = src.new_page()
    p.insert_text((72, 120), "Photo of a receipt 99", fontsize=24)
    p.get_pixmap(dpi=150).save(str(tmp_path / "photo.png"))
    assert "receipt" in ocr.ocr_text(str(tmp_path / "photo.png"), ["eng"])
    assert "eng" in ocr.installed_languages()
    assert os.path.exists(os.path.join(ocr.tessdata_dir(), "eng.traineddata"))   # copied into the app folder


@needs_tess
def test_ocr_sideways_scan_made_upright_by_rotation(tmp_path, settings):
    """Review finding: a sideways scan turned upright with /Rotate was read as garbage; the text layer
    must also sit exactly over the visible words."""
    import io
    from PIL import Image
    from udp import ocr
    src = fitz.open()
    p = src.new_page(width=842, height=595)
    p.insert_text((60, 120), "Sideways scan HELLO WORLD 4711", fontsize=30)
    im = Image.open(io.BytesIO(p.get_pixmap(dpi=150).tobytes("png"))).rotate(90, expand=True)
    b = io.BytesIO()
    im.save(b, "PNG")
    scan = fitz.open()
    sp = scan.new_page(width=595, height=842)
    sp.insert_image(sp.rect, stream=b.getvalue())
    sp.set_rotation(90)
    scan.save(str(tmp_path / "side.pdf"))
    out, n = ocr.ocr_pdf(str(tmp_path / "side.pdf"), str(tmp_path / "side_ocr.pdf"), ["eng"])
    page = fitz.open(out)[0]
    words = page.get_text("words")
    assert "HELLO" in [w[4] for w in words] and "4711" in [w[4] for w in words]
    hello = next(fitz.Rect(w[:4]) for w in words if w[4] == "HELLO") * page.rotation_matrix
    assert 180 < hello.x0 < 330 and 90 < hello.y0 < 110                # where it is seen on screen
