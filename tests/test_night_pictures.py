"""30 Dec 2026 – pictures as people need them: under so many KB, in cm, cut where he draws, phone and browser formats in the PDF
editor; the other PDF tools work on what is open; a result has a way on."""
import os

import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from udp import pdf_edit as pe
from udp import pdf_tools as pt
from udp.images import ImageBatch, ImageOptions, convert_file, run_batch

from .test_night_crop import editor, make, photo, pump, qapp, qtbot, until  # noqa: F401


# ------------------------------------------------------------------ the engine
def noisy(path, w=1600, h=1200):
    rng = np.random.default_rng(1)
    a = np.asarray(Image.fromarray(rng.integers(0, 255, (h // 8, w // 8, 3), np.uint8)).resize((w, h)))
    Image.fromarray(a).save(path, quality=97)
    return str(path)


@pytest.mark.parametrize("kb", [20, 50, 200])
def test_a_file_under_so_many_kb(tmp_path, kb):
    out = convert_file(noisy(tmp_path / "a.jpg"), ImageOptions(max_kb=kb, suffix="_s"))[0]
    assert 0.6 * kb * 1000 < os.path.getsize(out) <= kb * 1000
    im = Image.open(out)
    assert abs(im.width / im.height - 4 / 3) < 0.02


def test_exact_size_under_so_many_kb_or_it_says_so(tmp_path):
    p = noisy(tmp_path / "a.jpg")
    out = convert_file(p, ImageOptions(max_kb=30, resize_mode="fill", width=413, height=531))[0]
    assert Image.open(out).size == (413, 531) and os.path.getsize(out) <= 30000
    b = run_batch(ImageBatch([p], ImageOptions(max_kb=2, resize_mode="fill", width=1000, height=1000, suffix="_x")))
    assert b.failed and "2 KB at this exact size" in b.failed[0][1] and not os.path.exists(tmp_path / "a_x.jpg")


def test_exact_size_cuts_instead_of_stretching(tmp_path):
    im = Image.new("RGB", (800, 400), "white")
    im.paste("black", (300, 100, 500, 300))                              # a square
    im.save(tmp_path / "a.png")
    out = Image.open(convert_file(str(tmp_path / "a.png"), ImageOptions(fmt="png", resize_mode="fill", width=200, height=200))[0])
    a = np.asarray(out.convert("L")) < 128
    assert abs(int(a.any(axis=0).sum()) - int(a.any(axis=1).sum())) <= 2


def test_each_picture_its_own_frame(tmp_path):
    im = Image.new("RGB", (400, 400), "white")
    im.paste("red", (0, 0, 200, 200))
    im.save(tmp_path / "a.png")
    im.save(tmp_path / "b.png")
    a, b = str(tmp_path / "a.png"), str(tmp_path / "b.png")
    o = ImageOptions(fmt="png", crop_frames={a: (0, 0, 0.5, 0.5), b: (0.5, 0.5, 1, 1)}, suffix="_c")
    got = run_batch(ImageBatch([a, b], o))
    px = {os.path.basename(p)[0]: (Image.open(p).size, Image.open(p).convert("RGB").getpixel((50, 50))) for p in got.outputs}
    assert px == {"a": ((200, 200), (255, 0, 0)), "b": ((200, 200), (255, 255, 255))}


# ------------------------------------------------------------------ the Images page
def test_a_passport_photo_with_the_frame_moved(qapp, qtbot, tmp_path):
    from udp.config import Settings
    from udp.gui.images_page import ImagesPage
    p = ImagesPage(Settings())
    qtbot.addWidget(p)
    p.resize(1100, 690)
    p.show()
    src = photo(tmp_path / "a.jpg", 900, 1200)
    p.add_files([src], select=True)
    p.crop.setCurrentIndex(p.crop.findData("35:45"))
    assert until(lambda: p.crop_canvas is not None and p.crop_canvas.isVisible() and p.crop_canvas.crop_quad)
    assert not p.preview.isVisible()
    c = p.crop_canvas
    r = c.crop_rect()
    assert r.width / r.height == pytest.approx(35 / 45, abs=0.01)
    at = fitz.Point(r.x0 + r.width / 2, r.y0 + r.height / 2) * c.to_disp
    a = QPoint(round(at.x), round(at.y))
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, a)
    QTest.mouseMove(c, a - QPoint(0, 40))
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, a - QPoint(0, 40))
    assert p.options().crop_frames[src][1] == pytest.approx(0, abs=0.01)       # (up to the top: the head stays on)
    p.resize_mode.setCurrentIndex(p.resize_mode.findData("cm"))
    p.max_kb.setValue(50)
    p._start()
    assert until(lambda: p.status.text().startswith("✓ 1 of 1"))
    assert "KB" in p.status.text()
    out = Image.open(p._batch.outputs[0])
    assert out.size == (413, 531) and round(out.info["dpi"][0]) == 300 and os.path.getsize(out.filename) <= 50000
    p.crop.setCurrentIndex(0)
    assert until(lambda: p.preview.isVisible() and not p.crop_area.isVisible())


# ------------------------------------------------------------------ PDF Tools
@pytest.mark.parametrize("ext", ["webp", "heic", "avif", "jfif"])
def test_phone_and_browser_pictures_open(tmp_path, ext):
    im = Image.open(photo(tmp_path / "a.jpg"))
    if ext == "heic":
        pytest.importorskip("pillow_heif").register_heif_opener()
    try:
        im.save(tmp_path / f"b.{ext}", "JPEG" if ext == "jfif" else None)
    except (KeyError, OSError):
        pytest.skip(f"this Pillow doesn't write {ext}")
    d = pt.open_pdf(str(tmp_path / f"b.{ext}"))
    assert d.is_pdf and d.page_count == 1 and d[0].get_images()
    (tmp_path / "bad.webp").write_bytes(b"nothing")
    with pytest.raises(pt.PdfError):
        pt.open_pdf(str(tmp_path / "bad.webp"))


def idle(t):
    pump(0.1)
    assert until(lambda: t.result.prog.isHidden())
    pump(0.1)


def test_tools_work_on_what_is_open_and_not_saved(editor, tmp_path, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Cancel)
    ed = editor
    pg = ed.pg
    ed.open_path(make(tmp_path / "a.pdf", 3))
    pump(0.3)
    ed.session.checkpoint()
    pe.add_text(ed.session.doc, 0, (100, 640, 500, 680), "NOT SAVED", size=14)
    ed._after_change()
    t = pg.show_tool("stamps")
    assert not asked and t.live_c.isVisible() and t.file.path.endswith("a.pdf")
    t.hf["top-left"].setText("{file}")
    t.h_go.click()
    idle(t)
    assert "in the open PDF" in t.result.msg.text() and t.show_b.isVisible()
    words = ed.session.doc[0].get_text()
    assert "Page 1 of 3" in words and "NOT SAVED" in words and "\na\n" in words and ed.session.undo_steps() == 2
    t = pg.show_tool("pagesetup")                                       # (from tool to tool: still the open one)
    t.r_paper.setCurrentIndex(t.r_paper.findData("a5"))
    t.resize_pages()
    idle(t)
    assert round(ed.session.doc[2].rect.width) == 420
    t.live_c.setChecked(False)
    t.resize_pages()
    idle(t)
    assert os.path.exists(tmp_path / "a_a5.pdf") and ed.session.undo_steps() == 3
    t = pg.show_tool("compress")
    assert not asked
    t.go.click()
    idle(t)
    small = fitz.open(t.result.paths[0])
    assert "NOT SAVED" in small[0].get_text() and round(small[0].rect.width) == 420
    pg.show_tool("redact")                                              # (this one reads the saved file: it asks first)
    assert len(asked) == 1 and pg._showing() == "compress"
    pg.show_tool("edit")
    for _ in range(3):
        ed._undo()
    assert round(ed.session.doc[0].rect.width) == 595 and "NOT SAVED" not in ed.session.doc[0].get_text()


def test_tools_take_a_photo_that_is_open(editor, tmp_path, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Cancel)
    ed = editor
    ed.open_path(photo(tmp_path / "p.jpg"))
    assert until(lambda: ed.session is not None)
    t = ed.pg.show_tool("pagesetup")
    t.r_paper.setCurrentIndex(t.r_paper.findData("a4"))
    t.resize_pages()
    idle(t)
    assert sorted(round(v) for v in ed.session.doc[0].rect[2:]) == [595, 842]
    ed.pg.show_tool("sign")
    assert asked and "as a PDF first" in asked[0] and ed.pg._showing() == "pagesetup"


# ------------------------------------------------------------------ a way on from every result
def test_what_comes_next(tmp_path):
    from udp.gui.next_step import steps_for
    assert [w for _l, _i, w in steps_for("a.jpg")] == ["pdf:edit", "images:enhance", "images"]
    assert [w for _l, _i, w in steps_for("a.jpg", "saved", ("images",))] == ["pdf:edit", "images:enhance"]
    assert [w for _l, _i, w in steps_for("a.mp4", "saved", ("editor",))] == ["player"]
    assert steps_for("a.zip", "saved") == []


def test_a_lone_figure_of_a_scan_keeps_its_whole_width(tmp_path):
    """A 6, 7 or 8 on its own: the box ended in the middle of it, and half of it went when the line was edited."""
    from udp import scan_edit as se
    from PIL import ImageDraw, ImageFont
    im = Image.new("L", (300, 60), 255)
    f = ImageFont.load_default(34)
    d = ImageDraw.Draw(im)
    d.text((20, 8), "Hen", font=f, fill=0)
    x0, y0, x1, y1 = d.textbbox((120, 8), "7", font=f)
    d.text((120, 8), "7", font=f, fill=0)
    g = np.asarray(im).copy()
    word = d.textbbox((20, 8), "Hen", font=f)
    got = se._measure([(*word, "Hen"), (x0, y0, (x0 + x1) / 2, y1, "7")], g, np.repeat(g[:, :, None], 3, 2), 1.0, 0, 0)
    a, b = got["words"][1]["x"]
    assert abs(a - x0) <= 2.5 and abs(b - x1) <= 1.5
