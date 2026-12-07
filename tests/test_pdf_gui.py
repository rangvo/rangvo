"""PDF Tools page, driven like a user would (offscreen). Screenshots when UDP_SHOTS is set."""
import os
import time
from pathlib import Path

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from udp.gui import theme  # noqa: E402

SHOTS = os.environ.get("UDP_SHOTS")


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_result(app, tool, secs=60):
    end = time.time() + secs
    pump(app, 0.1)
    while time.time() < end and tool.result.prog.isVisible():
        pump(app, 0.05)
    pump(app, 0.1)
    return tool.result.msg.text()


def shot(w, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        w.grab().save(str(Path(SHOTS) / f"{name}.png"))


def make_pdf(path, pages, email=False):
    doc = fitz.open()
    for i, t in enumerate(pages):
        p = doc.new_page()
        p.insert_text((72, 90), f"Chapter {i + 1}", fontsize=20, fontname="hebo")
        p.insert_textbox(fitz.Rect(72, 120, 520, 400), t, fontsize=12, fontname="helv")
        if email and i == 0:
            p.insert_text((72, 450), "Contact: tanmoy@example.com", fontsize=12)
    doc.set_metadata({"author": "Secret Author"})
    doc.save(str(path))
    return str(path)


def test_pdf_tools_page(app, settings, tmp_path):
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    page.resize(1280, 760)
    page.show()
    pump(app, 0.3)
    src = make_pdf(tmp_path / "Report.pdf", ["The rent is 1500 rupees.", "Second page.", "Third page."], email=True)

    # --- edit a typo
    ed = page.show_tool("edit")
    ed.open_path(src)
    pump(app, 0.3)
    blocks = __import__("udp.pdf_edit", fromlist=["x"]).text_blocks(ed.session.doc, 0)
    rent = next(b for b in blocks if "1500" in b.text)
    ed._clicked(rent.rect[0] + 3, rent.rect[1] + 3)
    assert ed.props.currentIndex() == 1 and "1500" in ed.t_text.toPlainText()
    ed.t_text.setPlainText("The rent is 1750 rupees.")
    ed._apply_text()
    pump(app, 0.2)
    assert "1750" in ed.session.doc[0].get_text() and ed.undo_b.isEnabled()
    shot(page, "p1_edit")
    ed._write(str(tmp_path / "Report_edited.pdf"))
    assert "1750" in fitz.open(tmp_path / "Report_edited.pdf")[0].get_text()

    # --- organise (Phase 34: the Edit tool showing all pages): rotate page 1, delete page 2, move page 3 first
    pg = page.show_tool("pages")
    assert pg is ed and pg.organising
    pg.open_path(src)
    pump(app, 0.2)
    assert pg.pages.list.count() == 3
    pg.pages.list.clearSelection()
    pg.pages.list.item(0).setSelected(True)
    pg.pages.rotate(90)
    pg.pages.list.clearSelection()
    pg.pages.list.item(1).setSelected(True)
    pg.pages.delete()
    pg.pages.move_to([1], 0)
    shot(page, "p2_pages")
    pg._write(str(tmp_path / "pages.pdf"))
    d = fitz.open(tmp_path / "pages.pdf")
    assert d.page_count == 2 and "Chapter 3" in d[0].get_text() and d[1].rotation == 90

    # --- merge
    mg = page.show_tool("merge")
    assert mg.table.rowCount() == 1                     # (Phase 80: the PDF you are working on comes first)
    from PIL import Image
    Image.new("RGB", (800, 600), (30, 90, 160)).save(tmp_path / "photo.jpg")
    mg.add_files([src, str(tmp_path / "photo.jpg")])
    mg.out.set(str(tmp_path / "merged.pdf"))
    mg._run()
    assert "Merged 3 file(s)" in wait_result(app, mg)
    assert fitz.open(tmp_path / "merged.pdf").page_count == 2 + 3 + 1
    shot(page, "p3_merge")

    # --- compress / convert / protect
    cp = page.show_tool("compress")
    cp.open_path(src)
    cp._run()
    assert "compressed" in wait_result(app, cp) or "already" in cp.result.msg.text()
    fr = page.show_tool("from")
    fr.open_path(src)
    fr._run()
    assert "Report.docx" in wait_result(app, fr)
    pr = page.show_tool("protect")
    pr.open_path(src)
    pr.open_pw.setText("abc")
    pr.open_pw2.setText("abc")
    pr._lock()
    assert "Report_protected.pdf" in wait_result(app, pr)
    assert fitz.open(tmp_path / "Report_protected.pdf").needs_pass
    shot(page, "p4_protect")

    # --- redact the email address
    rd = page.show_tool("redact")
    rd.open_path(src)
    next(c for c in rd.pats if c.text().startswith("Email")).setChecked(True)
    rd._find()
    assert rd.list.count() == 1 and rd.view.canvas.overlays
    shot(page, "p5_redact")
    rd._run()
    assert "Report_redacted.pdf" in wait_result(app, rd)
    red = fitz.open(tmp_path / "Report_redacted.pdf")
    assert "tanmoy@example.com" not in red[0].get_text() and not red.metadata.get("author")

    # --- compare the original with the edited version
    cm = page.show_tool("compare")
    cm.old.set(src)
    cm.new.set(str(tmp_path / "Report_edited.pdf"))
    cm._run()
    wait_result(app, cm)
    assert cm.changes.count() >= 1 and "1750" in cm.changes.item(0).text()
    shot(page, "p6_compare")

    # --- to PDF with a password, and OCR tool builds its language list
    tp = page.show_tool("to")
    tp.add_paths([str(tmp_path / "photo.jpg")])
    tp.out.set(str(tmp_path / "photo.pdf"))
    tp.pw.setText("pw1")
    tp._run()
    assert "password-protected" in wait_result(app, tp)
    oc = page.show_tool("ocr")
    assert oc.langs.count() >= 25
    shot(page, "p7_ocr")
    page.show_tool("split")
    shot(page, "p8_split")
    assert page.shutdown()


def test_organise_keeps_protection_and_duplicates_are_separate(app, settings, tmp_path, monkeypatch):
    from udp.gui import pdf_page
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(pdf_page, "ask_password", lambda *a, **k: "u")
    src = str(tmp_path / "prot.pdf")
    d = fitz.open()
    for i in range(2):
        d.new_page().insert_text((72, 72), f"Page {i + 1}")
    d.set_toc([[1, "Start", 1]])
    d.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o",
           permissions=int(fitz.PDF_PERM_PRINT | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE))
    page = PdfToolsPage(settings)
    pg = page.show_tool("pages")
    pg.open_path(src)
    pg.pages.list.clearSelection()
    pg.pages.list.item(0).setSelected(True)
    pg.pages.duplicate()                             # page 1, page 1 (copy), page 2
    pg.pages.list.clearSelection()
    pg.pages.list.item(1).setSelected(True)
    pg.pages.rotate(90)                              # only the copy
    out = str(tmp_path / "out.pdf")
    pg._write(out)
    r = fitz.open(out)
    assert r.needs_pass and r.authenticate("u") == 2
    assert r.page_count == 3 and [p.rotation for p in r] == [0, 90, 0]
    assert r.get_toc()[0][1] == "Start"                                    # bookmarks kept
    o = fitz.open(out)
    assert o.authenticate("o") == 4                                        # the author's owner password still works
