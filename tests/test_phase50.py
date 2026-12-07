"""Phase 50 – where you are in the book, at a glance, and the paper (the owner, 1 Nov 2026: "a book reader knows
without the page number whether he has read more or less than half – right now it always looks like more than
half"; his video of a real book; his choices: thickness from the real page count, a gentle bow of the pages, the
paper to choose from Plain white / Uncoated offset / Coated glossy / Cream offset / Recycled, all switchable)."""
import pymupdf
import pytest
from PySide6.QtCore import QPointF

from udp.gui import book_view
from udp.library import Library


def make_pdf(path, pages):
    d = pymupdf.open()
    for i in range(pages):
        pg = d.new_page(width=420, height=600)
        pg.insert_text((50, 80), f"Page {i + 1}", fontsize=14)
    d.save(str(path))
    return str(path)


@pytest.fixture()
def lib(tmp_path, settings):
    lb = Library(tmp_path / "lib.db")
    yield lb
    lb.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a, "Paper")
    yield a
    theme.apply(a, "Dark")


def open_reader(app, lib, tmp_path, settings, pages, at):
    from udp.gui.library_page import ReaderView
    b = lib.add(make_pdf(tmp_path / f"b{pages}.pdf", pages))
    settings.reader_mode, settings.reader_page_effect = "dual", "curl"
    r = ReaderView(lib, settings)
    r.resize(1500, 900)
    r.show()
    assert r.open_book(lib.get(b.id))
    r.go(at, force=True)
    app.processEvents()
    return r


def test_thickness_follows_the_page_count_and_where_you_are():
    pw = 480.0
    assert book_view.block_thickness(20, pw) < book_view.block_thickness(70, pw) < book_view.block_thickness(300, pw)
    assert book_view.block_thickness(5000, pw) == pytest.approx(pw * book_view.DEPTH)      # a limit for huge books
    assert book_view.block_thickness(2, pw) >= 3.0
    left, right = book_view.sides(70, 13, pw)                    # page 14 of 70: a thin wedge left, thick block right
    assert right > 3 * left and left + right == pytest.approx(book_view.block_thickness(70, pw))
    left2, right2 = book_view.sides(70, 55, pw)                  # past the middle: the other way round
    assert left2 > 3 * right2
    assert book_view.sides(70, None, pw)[0] == 0.0               # the cover alone: everything on the right


def test_before_and_past_the_middle_look_different(app, lib, tmp_path, settings):
    """The thick side shows its block of leaves beside the page; the thin side hardly any."""
    settings.reader_paper = "white"
    r = open_reader(app, lib, tmp_path, settings, 300, 30)
    geo = r.canvas.book_geo
    img = r.canvas.grab().toImage()

    def block_px(side):                    # pixels of the block just beyond the outer edge (not the background)
        x0 = geo["spine"] + geo["pw"] + 2 if side == "right" else geo["spine"] - geo["pw"] - 3
        step = 1 if side == "right" else -1
        y = int(geo["top"] + geo["ph"] * 0.5)
        bg = img.pixelColor(2, 2)
        n = 0
        for k in range(40):
            c = img.pixelColor(int(x0 + step * k), y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 12:
                n += 1
        return n
    early = (block_px("left"), block_px("right"))
    r.go(270, force=True)
    app.processEvents()
    img = r.canvas.grab().toImage()
    late = (block_px("left"), block_px("right"))
    r.close_book()
    assert early[1] > early[0] + 10 and late[0] > late[1] + 10, (early, late)


def test_the_thick_side_bows_more(app, lib, tmp_path, settings):
    r = open_reader(app, lib, tmp_path, settings, 300, 30)
    assert book_view.bow(r.canvas, "right") > 0.8 and book_view.bow(r.canvas, "left") < 0.2
    settings.reader_book_depth = False                           # switched off: both sides alike, as before
    assert book_view.bow(r.canvas, "right") == book_view.bow(r.canvas, "left") == 0.5
    r.close_book()


def test_switching_the_depth_off_gives_the_old_look(app, lib, tmp_path, settings):
    settings.reader_book_depth = False
    r = open_reader(app, lib, tmp_path, settings, 300, 30)
    r.canvas.repaint()                                           # (the old few page edges – drawn without error)
    assert r.canvas.book_geo and r.booklike()
    r.close_book()


@pytest.mark.parametrize("kind", list(book_view.PAPERS))
def test_every_paper(app, lib, tmp_path, settings, kind):
    settings.reader_paper = kind
    r = open_reader(app, lib, tmp_path, settings, 12, 3)
    pm = r.canvas.pixmap(4, r.zoom)
    blank = pm.toImage().pixelColor(pm.width() // 2, int(pm.height() * 0.8))       # an empty part of the page
    want = book_view.PAPERS[kind]["tint"] or "#ffffff"
    from PySide6.QtGui import QColor
    assert abs(blank.lightness() - QColor(want).lightness()) <= 16
    if kind == "cream":
        assert blank.red() > blank.blue() + 10                   # warm
    assert r.canvas.paper_color() == (book_view.PAPERS[kind]["tint"] or "#ffffff")
    c = r.begin_curl(1)
    c.move_to(QPointF(c.g.x() - c.rect.width() * 0.6, c.g.y()))
    r.canvas.repaint()
    assert c.sheen == book_view.PAPERS[kind]["sheen"]            # glossy shines more on the bend, matte less
    r.canvas.turning = None
    r.close_book()


def test_paper_only_with_the_normal_theme(app, lib, tmp_path, settings):
    settings.reader_paper = "cream"
    r = open_reader(app, lib, tmp_path, settings, 12, 3)
    r.theme = "Night"
    assert r.canvas.paper_kind() == "white"                     # a reading theme keeps its own colours
    r.close_book()


def test_settings_dialog_has_paper_and_depth(app, settings, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from udp.gui.settings_dialog import SettingsDialog
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Ok)
    d = SettingsDialog(settings)
    assert d.paper_kind.currentData() == "offset" and d.book_depth.isChecked()          # the defaults
    d.paper_kind.setCurrentIndex(d.paper_kind.findData("glossy"))
    d.book_depth.setChecked(False)
    d._save()
    out = d.result_settings()
    assert out.reader_paper == "glossy" and out.reader_book_depth is False
