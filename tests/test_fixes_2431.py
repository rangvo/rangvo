"""2.43.1 – the owner's report of 14 Nov 2026 (five screenshots):
* an edited line came out as empty boxes – a PDF's own font copy is reused only with a full Unicode character map;
* Compare showed the files only after pressing Compare, and Swap emptied the views – shown at once, compared by itself;
* Convert to PDF: a preview, Paste from the clipboard, and Remove / Delete that work with nothing selected;
* a yellow page: the paper is now made white without a halo, by selecting the paper and pressing Delete (the
  "Clean background…" button is gone – the owner: "just remove it");
* a box dragged over blank paper on a scan selected an "area" – only paper: nothing is selected;
* Ctrl+F (and the other keys everyone knows) in PDF Tools and Downloads."""
import io
import os

import numpy as np
import pymupdf as fitz
import pytest
from fontTools.ttLib import TTFont
from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtGui import QImage, QShortcut
from PySide6.QtWidgets import QApplication, QMessageBox

from udp import app_keys as ak
from udp import docscan
from udp import page_objects as po
from udp import pdf_edit as pe
from udp.gui import pdf_page as gp

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _yellow_page(path, text=True):
    """A yellowed book page with uneven light and grain, as a JPEG photo."""
    import cv2
    rng = np.random.default_rng(1)
    H, W = 900, 620
    yy, xx = np.mgrid[0:H, 0:W]
    light = 1 - 0.15 * ((xx - W * 0.6) ** 2 + (yy - H * 0.4) ** 2) / (W ** 2)
    img = np.stack([236 * light, 220 * light, 156 * light], -1) + rng.normal(0, 3, (H, W, 1))
    img = np.clip(img, 0, 255).astype(np.uint8)
    if text:
        for i in range(12):
            cv2.putText(img, "withdrew them, and rising to his feet", (50, 120 + i * 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (40, 30, 20), 2)
    cv2.imwrite(str(path), cv2.cvtColor(img, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 75])
    return img


def _scan_pdf(tmp_path):
    jpg = tmp_path / "page.jpg"
    _yellow_page(jpg)
    d = fitz.open()
    p = d.new_page(width=620 * 0.75, height=900 * 0.75)
    p.insert_image(p.rect, filename=str(jpg))
    out = tmp_path / "scan.pdf"
    d.save(str(out))
    return str(out)


# ---------------------------------------------------------------- the boxes after an edit
def test_a_font_copy_without_a_unicode_map_is_not_reused():
    f = TTFont(os.path.join(ROOT, "assets", "fonts", "Inter-Regular.ttf"))
    b = io.BytesIO()
    f.save(b)
    assert pe._covers(b.getvalue(), "PARGANAS, A.R.A. - I KOLKATA")
    f["cmap"].tables = [t for t in f["cmap"].tables if not t.isUnicode()]
    b = io.BytesIO()
    f.save(b)
    assert not pe._covers(b.getvalue(), "PARGANAS")                  # (it drew empty boxes before)
    assert not pe._covers(b"\x00\x01 not a font", "A")


# ---------------------------------------------------------------- white paper
def test_a_yellow_page_becomes_white_without_a_halo(tmp_path):
    img = _yellow_page(tmp_path / "y.jpg")
    import cv2
    img = cv2.cvtColor(cv2.imread(str(tmp_path / "y.jpg")), cv2.COLOR_BGR2RGB)
    out = docscan.white_paper(img).astype(np.int16)
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    ink = gray < 110
    paper = cv2.erode((~ink).astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
    assert np.mean(out[paper].min(1) < 245) < 0.01                  # (white – also right beside the letters)
    assert np.mean((out.max(2) - out.min(2))[paper] > 8) < 0.01      # (no yellow left)
    assert out[ink].mean() < gray[ink].mean() + 15                   # (the letters stay dark)


def test_the_paper_is_selected_and_delete_makes_it_white(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))
    src = _scan_pdf(tmp_path)
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    try:
        ed = pg.show_tool("edit")
        ed.open_path(src)
        pump(app, 0.3)
        assert not ed.clean_b.isVisible()                            # (the separate button is gone)
        doc = ed.session.doc
        paper = [o for o in po.objects(doc, 0) if isinstance(o, po.ScanPaper)]
        assert len(paper) == 1 and po.label(paper[0]).startswith("Paper")
        assert paper[0] not in po.inside(doc, 0, doc[0].rect)        # (never in a dragged box or Ctrl+A)
        with pytest.raises(ValueError):
            po.move(doc, paper[0], (0, 0, 10, 10))
        ed._select(paper[0], apply=False)
        assert "Delete makes it white" in ed.i_info.text() and not ed.view.canvas.movable
        corner = fitz.Rect(5, 5, 40, 40)                             # (blank paper)
        before = doc[0].get_pixmap(clip=corner).samples
        ed._delete_selection()
        pump(app, 0.2)
        px = ed.session.doc[0].get_pixmap(clip=corner)
        a = np.frombuffer(px.samples, np.uint8).reshape(px.height, px.width, px.n)
        assert a.min() >= 240 and px.samples != before
        assert "withdrew" not in "" and ed.session.dirty            # (one undo step; Ctrl+Z brings the paper back)
        ed._undo()
        assert ed.session.doc[0].get_pixmap(clip=corner).samples == before
    finally:
        for d in pg.tools["edit"].docs:
            d["session"].dirty = False
        pg.close()


def test_a_box_over_blank_paper_selects_nothing(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))
    src = _scan_pdf(tmp_path)
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    try:
        ed = pg.show_tool("edit")
        ed.open_path(src)
        pump(app, 0.3)
        doc = ed.session.doc
        blank, inked = fitz.Rect(20, 10, 80, 50), fitz.Rect(30, 80, 300, 130)
        assert not gp._has_ink(doc, 0, blank) and gp._has_ink(doc, 0, inked)
        ed._marquee(blank)
        assert ed.sel is None and "Only paper there" in ed.result.msg.text()
        ed._marquee(inked)
        assert isinstance(ed.sel, po.ScanPicture)                    # (something there: selected, as before)
    finally:
        pg.close()


# ---------------------------------------------------------------- Compare
def _pdf(path, text):
    d = fitz.open()
    d.new_page().insert_text((72, 72), text, fontsize=14)
    d.save(str(path))
    return str(path)


def test_compare_shows_the_files_at_once_and_after_swap(app, tmp_path):  # noqa: F811
    from udp import config
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    try:
        t = pg.show_tool("compare")
        a, b = _pdf(tmp_path / "a.pdf", "Hello world"), _pdf(tmp_path / "b.pdf", "Hello there")
        t.old.set(a)
        pump(app, 0.05)
        assert t.vold.doc is not None and t.vnew.doc is None         # (shown before Compare)
        t.new.set(b)
        pump(app, 0.05)
        assert t.vnew.doc is not None
        for _ in range(150):                                         # (both chosen: compared by itself)
            pump(app, 0.1)
            if t.res is not None:
                break
        assert t.res is not None and t.changes.count() >= 1
        t.swap()
        pump(app, 0.05)
        assert t.vold.doc is not None and t.vnew.doc is not None     # (Swap keeps them shown …)
        for _ in range(150):
            pump(app, 0.1)
            if t.res is not None:
                break
        assert t.res is not None and t.res.old == b                  # (… and compares again)
    finally:
        pg.close()


# ---------------------------------------------------------------- Convert to PDF
@pytest.fixture
def topdf(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import config, paths
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    yield pg.show_tool("to")
    pg.close()


def test_convert_to_pdf_preview_remove_and_delete(app, topdf, tmp_path):  # noqa: F811
    t = topdf
    pdf = _pdf(tmp_path / "x.pdf", "Preview me")
    img = QImage(120, 80, QImage.Format_RGB32)
    img.fill(0xFF3366CC)
    png = str(tmp_path / "pic.png")
    img.save(png)
    docx = str(tmp_path / "letter.docx")
    open(docx, "wb").close()
    t.add_paths([pdf])
    assert t.preview.pixmap() is not None and not t.preview.pixmap().isNull()
    t.add_paths([png])
    assert not t.preview.pixmap().isNull()
    t.add_paths([docx])
    assert "Word file" in t.preview.text()
    t.list.clearSelection()
    t.list.setCurrentRow(0)
    t.list.clearSelection()
    t._remove()                                                      # (nothing selected: the one shown goes)
    assert t.list.count() == 2
    t.list.setCurrentRow(0)
    t.list.item(0).setSelected(True)
    t.list.setFocus()
    sc = [s for s in t.list.findChildren(QShortcut)] + [s for s in t.findChildren(QShortcut)]
    dele = next(s for s in sc if s.key().toString() in ("Del", "Delete"))
    dele.activated.emit()
    assert t.list.count() == 1


def test_paste_a_picture_text_links_and_files(app, topdf, tmp_path):  # noqa: F811
    t = topdf
    cb = QApplication.clipboard()
    img = QImage(60, 40, QImage.Format_RGB32)
    img.fill(0xFF00AA00)
    cb.setImage(img)
    assert t.paste() == 1 and t.list.item(0).data(256).endswith(".png")
    assert os.path.isfile(t.list.item(0).data(256))
    cb.setText("Some notes to keep")
    assert t.paste() == 1 and t.list.item(1).data(256).endswith(".txt")
    cb.setText("https://example.org/a https://example.org/b")
    assert t.paste() == 2 and t.list.item(3).data(256) == "https://example.org/b"
    f = _pdf(tmp_path / "copied.pdf", "copied")
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(f)])
    cb.setMimeData(md)
    assert t.paste() == 1 and os.path.normpath(t.list.item(4).data(256)) == os.path.normpath(f)   # (Qt: "/" paths)
    cb.clear()
    assert t.paste() == 0 and "nothing on the clipboard" in t.result.msg.text()


# ---------------------------------------------------------------- the keys everyone knows
def test_the_familiar_keys_are_there():
    k = {a: ak.keys(None, a) for a in ("pdf.find", "pdf.save", "pdf.save_as", "pdf.open", "pdf.close",
                                       "pdf.mode_select", "pdf.mode_text", "pdf.next_page", "pdf.goto_page",
                                       "downloads.search")}
    assert k["pdf.find"] == ["Ctrl+F", "Ctrl+H"] and k["pdf.save"] == ["Ctrl+S"]
    assert k["pdf.save_as"] == ["Ctrl+Shift+S"] and k["pdf.open"] == ["Ctrl+O"] and k["pdf.close"] == ["Ctrl+W"]
    assert k["pdf.mode_select"] == ["V"] and k["pdf.mode_text"] == ["T"] and k["pdf.next_page"] == ["PgDown"]
    assert k["downloads.search"] == ["Ctrl+F"]


def _fire(widget, key):
    s = next(s for s in widget.findChildren(QShortcut) if s.key().toString() == key)
    s.activated.emit()


def test_ctrl_f_and_the_mode_keys_in_edit(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    try:
        ed = pg.show_tool("edit")
        d = fitz.open()
        for i in range(3):
            d.new_page().insert_text((72, 72), f"Page {i + 1}")
        p = str(tmp_path / "k.pdf")
        d.save(p)
        ed.open_path(p)
        pump(app, 0.2)
        found = []
        monkeypatch.setattr(ed, "_find_replace", lambda: found.append(1))
        _fire(ed, "Ctrl+F")
        _fire(ed, "Ctrl+H")
        assert found == [1, 1]
        _fire(ed, "T")
        assert ed.modes.checkedId() == 1
        _fire(ed, "V")
        assert ed.modes.checkedId() == 0
        _fire(ed.view, "PgDown")
        assert ed.view.pno == 1
        _fire(ed.view, "Ctrl+End")
        assert ed.view.pno == 2
        _fire(ed.view, "PgUp")
        assert ed.view.pno == 1
    finally:
        pg.close()


def test_a_restored_pdf_is_kept_even_when_python_reuses_a_number(app, tmp_path, monkeypatch):  # noqa: F811
    """Phase 82's autosave knew a PDF by id(session); Python gives a closed PDF's number to the next one, so a
    restored PDF could look 'already copied' and its copy was lost (seen when the tests ran in another order)."""
    import itertools
    from udp import config, recovery
    for m in recovery.entries():
        recovery.remove(m["key"])
    monkeypatch.setattr(gp, "_REC_TOKENS", itertools.repeat(7))          # (every PDF gets the same number)
    monkeypatch.setattr(gp, "_PASSWORDS", {})
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))
    a = str(tmp_path / "deed.pdf")
    d = fitz.open()
    d.new_page().insert_text((72, 72), "Page 1")
    d.save(a)
    pg = gp.PdfToolsPage(config.Settings())
    try:
        ed = pg.show_tool("edit")
        ed.open_path(a)
        ed.session.checkpoint()
        ed.session.doc[0].insert_text((72, 300), "KEPT", fontsize=12)
        assert pg.autosave() == 1
        ed.session.dirty = False
        monkeypatch.setattr(recovery, "RUN", "next-start")
        [m] = recovery.pending()
        ed.close_file()
        assert pg.restore([m]) == 1
        assert len(recovery.mine()) == 1 and "KEPT" in fitz.open(recovery.mine()[0]["pdf"])[0].get_text()
        ed.session.dirty = False
    finally:
        for m in recovery.entries():
            recovery.remove(m["key"])
        pg.close()
