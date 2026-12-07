"""Phase 101 – every PDF tool tab: Batch without the empty gap, Merge with total pages / drag order / hints, Split that
greys out what can't apply and checks the ranges, Windows-style paths, Save as rows, "page 3 of 17" with Stop,
Word export reading scanned pages page by page, Convert to PDF's headers and page limit, OCR's language picker."""
from __future__ import annotations

import os

import pymupdf as fitz
import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def page(qapp_85, settings, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    pg = PdfToolsPage(settings)
    pg.resize(1366, 768)
    pg.show()
    qapp_85.processEvents()
    yield pg
    pg.close()


def _pdf(path, n=3, toc=False) -> str:
    d = fitz.open()
    for i in range(n):
        d.new_page().insert_text((72, 100), f"Page {i + 1} of the order", fontsize=14)
    if toc:
        d.set_toc([[1, "One", 1], [1, "Two", 2]])
    d.save(path)
    return str(path)


# ------------------------------------------------------------------ Batch
def test_batch_options_take_only_their_own_height_and_the_table_says_what_to_do(qapp_85, page):  # noqa: F811
    from udp.gui.style_bar import FitStack
    bt = page.show_tool("batch")
    assert isinstance(bt.opts, FitStack) and bt.table.empty_text.startswith("Choose a folder")
    bt.action.setCurrentIndex(bt.action.findData("compress"))
    qapp_85.processEvents()
    small = bt.opts.sizeHint().height()
    bt.action.setCurrentIndex(bt.action.findData("numbers"))
    qapp_85.processEvents()
    big = bt.opts.sizeHint().height()
    assert small < big and small == bt.pages["compress"].sizeHint().height()      # (no gap: its own height)


# ------------------------------------------------------------------ Merge
def test_merge_total_pages_order_by_drag_and_the_two_file_hint(qapp_85, page, tmp_path):  # noqa: F811
    from PIL import Image
    mg = page.show_tool("merge")
    mg._clear_all()
    assert mg.table.empty_text.startswith("Drop files here") and not mg.go.isEnabled() and mg.need.isVisible()
    a = _pdf(tmp_path / "a.pdf", 3)
    Image.new("RGB", (60, 40), (9, 9, 9)).save(tmp_path / "p.png")
    (tmp_path / "w.docx").write_bytes(b"x")
    mg.add_files([a])
    assert not mg.go.isEnabled() and mg.need.text() == "Add at least 2 files"
    mg.add_files([str(tmp_path / "p.png"), str(tmp_path / "w.docx")])
    assert mg.go.isEnabled() and not mg.need.isVisible()
    tot = [mg.table.item(r, mg.C_TOTAL).text() for r in range(3)]
    assert tot == ["3", "1", "–"]
    pages = mg.table.item(0, mg.C_PAGES)
    pages.setText("2-9")                                       # past the end: said in red, with the reason
    assert "doesn't exist" in pages.toolTip() and pages.foreground().color().name() != "#000000"
    pages.setText("2-3")
    assert pages.toolTip() == "Pages 1–3"
    mg.table.move_rows([0], 3)                                 # dragged to the end: the whole row goes along
    names = [mg.table.item(r, mg.C_FILE).text() for r in range(3)]
    assert names == ["p.png", "w.docx", "a.pdf"] and mg.table.item(2, mg.C_PAGES).text() == "2-3"
    assert mg.table.item(2, mg.C_TOTAL).text() == "3"


# ------------------------------------------------------------------ Split
def test_split_greys_out_what_cant_apply_and_checks_the_ranges(qapp_85, page, tmp_path):  # noqa: F811
    sp = page.show_tool("split")
    sp.open_path(_pdf(tmp_path / "plain.pdf", 3))
    qapp_85.processEvents()
    assert not sp.r_bm.isEnabled() and sp.r_bm.toolTip() == "This PDF has no bookmarks"
    assert sp.ranges.isEnabled() and not sp.every.isEnabled() and not sp.size.isEnabled()
    assert not sp.go.isEnabled() and "Type the page ranges" in sp.why.text()
    sp.ranges.setText("1-2, 9")
    assert not sp.go.isEnabled() and "doesn't exist" in sp.why.text()
    sp.ranges.setText("1-2, 3")
    assert sp.go.isEnabled() and sp.why.text() == ""
    sp.r_every.setChecked(True)
    assert sp.every.isEnabled() and not sp.ranges.isEnabled() and sp.go.isEnabled()
    sp.open_path(_pdf(tmp_path / "book.pdf", 3, toc=True))
    qapp_85.processEvents()
    assert sp.r_bm.isEnabled()


# ------------------------------------------------------------------ paths, Save as, page by page
def test_full_paths_are_shown_the_windows_way(qapp_85):  # noqa: F811
    from udp.gui.pdf_page import FileField
    f = FileField(mode="save")
    f.set("C:/Users/me/report.docx", emit=False)
    assert f.edit.text() == os.path.normpath("C:/Users/me/report.docx")
    seen = []
    f.changed.connect(seen.append)
    f.accepted = "C:/Users/me/report.docx"
    f._typed()                                                 # (the same file, only written differently)
    assert seen == []


def test_convert_has_a_save_as_row_that_follows_until_you_change_it(qapp_85, page, tmp_path):  # noqa: F811
    fr = page.show_tool("from")
    src = _pdf(tmp_path / "order.pdf", 2)
    fr.open_path(src)
    qapp_85.processEvents()
    fr.fmt.setCurrentIndex(fr.fmt.findData("docx"))
    assert fr.out.path.endswith("order.docx") and fr.read_scans.isVisibleTo(fr) and fr.read_scans.isChecked()
    fr.fmt.setCurrentIndex(fr.fmt.findData("xlsx"))
    assert fr.out.path.endswith("order.xlsx") and not fr.read_scans.isVisibleTo(fr)
    fr.out.set(str(tmp_path / "mine.xlsx"))                     # your own choice: kept
    fr.fmt.setCurrentIndex(fr.fmt.findData("rtf"))
    assert fr.out.path.endswith("mine.xlsx")
    fr.fmt.setCurrentIndex(fr.fmt.findData("png"))             # (pictures go into a folder named as typed)
    fr.out.set(src)                                            # the PDF itself: refused
    fr._run()
    assert "never written over" in fr.result.msg.text()


def test_a_job_with_stop_shows_it_and_the_page_it_is_on(qapp_85, page):  # noqa: F811
    import threading
    fr = page.show_tool("from")
    ev = threading.Event()
    fr.result.stop_ev = ev
    fr.result.busy("Converting…", True)
    assert fr.result.stop_b.isVisibleTo(fr) and fr.result.stop_b.isEnabled()
    fr.result.progress(0.4, "page 3 of 17")
    assert fr.result.msg.text() == "Converting – page 3 of 17"
    fr.result.stop_b.click()
    assert ev.is_set() and fr.result.msg.text() == "Stopping…"
    fr.result.done("Saved")
    assert not fr.result.stop_b.isVisibleTo(fr)


def test_progress_labels_cross_the_helper_process(tmp_path):
    from udp import pdf_jobs
    src = _pdf(tmp_path / "t.pdf", 3)
    seen = []
    out = pdf_jobs.run("pdf_to_docx", progress=lambda f, label="": seen.append(label), path=src,
                       out=str(tmp_path / "t.docx"))
    assert os.path.exists(out) and any(lb.startswith("page ") and " of 3" in lb for lb in seen)


# ------------------------------------------------------------------ Word export: scanned pages read page by page
def _mixed(path) -> str:
    doc = fitz.open()
    doc.new_page().insert_text((72, 100), "First typed page about the hearing.", fontsize=14)
    tmp = fitz.open()
    t = tmp.new_page()
    t.insert_text((72, 120), "SCANNED NOTICE OF APPEAL", fontsize=26)
    t.insert_text((72, 170), "The appeal is admitted today.", fontsize=20)
    p2 = doc.new_page()
    p2.insert_image(p2.rect, pixmap=t.get_pixmap(dpi=200))
    doc.new_page().insert_text((72, 100), "Third typed page with the order.", fontsize=14)
    doc.save(path)
    return str(path)


def test_a_pdf_mixing_typed_and_scanned_pages_becomes_one_word_file_in_order(tmp_path):
    from docx import Document

    from udp import ocr
    from udp import pdf_convert as pcv
    if not ocr.installed_languages():
        pytest.skip("Tesseract's English isn't installed here")
    src = _mixed(tmp_path / "mixed.pdf")
    out = pcv.pdf_to_docx(src, str(tmp_path / "mixed.docx"))
    paras = [p.text for p in Document(out).paragraphs if p.text.strip()]
    i1 = next(i for i, t in enumerate(paras) if "First typed page" in t)
    i2 = next(i for i, t in enumerate(paras) if "NOTICE OF APPEAL" in t.upper())
    i3 = next(i for i, t in enumerate(paras) if "Third typed page" in t)
    assert i1 < i2 < i3                                        # in the PDF's order, the scan as real text
    out2 = pcv.pdf_to_docx(src, str(tmp_path / "plain.docx"), read_scans=False)     # off: as it is
    assert not any("NOTICE" in p.text.upper() for p in Document(out2).paragraphs)


def test_word_files_are_joined_with_their_pictures(tmp_path):
    from docx import Document
    from docx.shared import Inches
    from PIL import Image

    from udp import docx_join
    for name, col in (("a", (200, 30, 30)), ("b", (30, 30, 200))):
        Image.new("RGB", (80, 40), col).save(tmp_path / f"{name}.png")
        d = Document()
        d.add_paragraph(f"part {name}")
        d.add_picture(str(tmp_path / f"{name}.png"), width=Inches(1))
        d.save(tmp_path / f"{name}.docx")
    out = docx_join.join([str(tmp_path / "a.docx"), str(tmp_path / "b.docx")], str(tmp_path / "ab.docx"))
    d = Document(out)
    assert [p.text for p in d.paragraphs if p.text] == ["part a", "part b"]
    assert len([r for r in d.part.rels.values() if "image" in r.reltype]) == 2


# ------------------------------------------------------------------ Convert to PDF; OCR
def test_convert_to_pdf_headers_and_page_limit(qapp_85, page):  # noqa: F811
    tp = page.show_tool("to")
    assert tp.list.empty_text.startswith("Drop files here")
    tp.depth.setCurrentIndex(0)
    assert not tp.max_pages.isEnabled()
    tp.depth.setCurrentIndex(1)
    assert tp.max_pages.isEnabled()


def test_ocr_save_as_snip_beside_browse_and_the_language_picker(qapp_85, page, tmp_path):  # noqa: F811
    oc = page.show_tool("ocr")
    assert oc.file.layout().indexOf(oc.snip_b) >= 0 and oc.snip_b.text() == "Snip from screen"
    src = _pdf(tmp_path / "scan.pdf", 1)
    oc.open_path(src)
    qapp_85.processEvents()
    oc.out_kind.setCurrentIndex(oc.out_kind.findData("pdf"))
    assert oc.out.path.endswith("scan_searchable.pdf")
    oc.out_kind.setCurrentIndex(oc.out_kind.findData("docx"))
    assert oc.out.path.endswith("scan_text.docx")
    assert oc._out_for(src, "pdf") != src                       # never the scan itself
    oc.lang_filter.setText("beng")
    shown = [oc.langs.item(i).text() for i in range(oc.langs.count()) if not oc.langs.item(i).isHidden()]
    assert shown and all("beng" in t.lower() for t in shown)
    oc.lang_filter.setText("")
    assert oc.lang_chosen.text().startswith("Selected: ")
