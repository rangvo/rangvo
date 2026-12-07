"""2.42.2 – the owner's report on Compare two versions:
* the PDF he had edited went into "Old", so the words he deleted were listed as "added": now the two are Original
  and Your version, the PDF you worked on goes to Your version, ⇄ Swap, and a note when the original looks newer;
* words he never touched (N-85, City:-, 24-Parganas) were listed as changed: in some fonts (Arial) the hyphen and the
  invisible soft hyphen are one shape, and edited text then read "N85" in the PDF's text layer (search and copy too).
  Edit now writes a hyphen and a space as themselves, and Compare reads a PDF as it looks;
* and the old name was still in the sidebar and in two messages."""
import io
import os
import pathlib
import time

import pymupdf as fitz
import pytest
from fontTools.ttLib import TTFont

from udp import article
from udp import pdf_edit as pe
from udp import pdf_tools as pt

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)

ROOT = pathlib.Path(__file__).resolve().parents[1]
LINE = "Flat No: N-85, City:- Not Specified, P.O:- NEW 24-Parganas"


def _shared_font() -> bytes:
    """A font like Arial: the soft hyphen and the non-breaking space use the hyphen's and the space's shapes."""
    f = TTFont(str(ROOT / "assets" / "fonts" / "Inter-Regular.ttf"))
    for t in f["cmap"].tables:
        if t.isUnicode():
            t.cmap[0xAD] = t.cmap[0x2D]
            t.cmap[0xA0] = t.cmap[0x20]
    b = io.BytesIO()
    f.save(b)
    return b.getvalue()


@pytest.fixture(scope="module")
def shared():
    return pe.FontChoice(name="Shared", buffer=_shared_font())


def _doc(text=LINE):
    d = fitz.open()
    d.new_page().insert_text((50, 100), text, fontsize=10, fontname="helv")
    return fitz.open("pdf", d.tobytes())


def _words(doc):
    return [w[4] for w in doc[0].get_text("words", sort=True)]


def test_edited_text_keeps_its_hyphens_and_spaces(shared, monkeypatch):
    monkeypatch.setattr(pe, "font_for", lambda *a, **k: shared)
    raw = _doc()
    b = pe.text_blocks(raw, 0)[0]
    pe.replace_text.__wrapped__(raw, b, b.text + " Birth:XX-XX-1XX7")      # (as 2.42.1 wrote it)
    assert "N\xad85," in _words(raw)                                        # (the owner's "N85")
    d = _doc()
    b = pe.text_blocks(d, 0)[0]
    pe.replace_text(d, b, b.text + " Birth:XX-XX-1XX7")
    w = _words(d)
    assert "N-85," in w and "City:-" in w and "24-Parganas" in w and "Birth:XX-XX-1XX7" in w
    assert not any("\xad" in x or "\xa0" in x for x in w)
    assert d[0].search_for("N-85")                                          # (search finds it)
    d.subset_fonts()                                                        # (as Save does)
    e = fitz.open("pdf", d.tobytes(garbage=3, deflate=True))
    assert "N-85," in _words(e)


def test_a_new_text_box_too(shared, monkeypatch):
    monkeypatch.setattr(pe, "font_for", lambda *a, **k: shared)
    d = _doc("x")
    pe.add_text(d, 0, (50, 200, 400, 260), "PIN:- 700053, P.O:- NEW")
    assert "PIN:-" in _words(d) and "P.O:-" in _words(d)


def test_every_form_of_the_text_map_is_put_right():
    cmap = ("/CIDInit /ProcSet findresource begin\n2 beginbfchar\n<0003> <00a0>\n<0010> <00AD>\nendbfchar\n"
            "2 beginbfrange\n<0020> <0022> <00ac>\n<0030> <0031> [<0041> <00ad>]\nendbfrange\nend\n")
    out = pe._plain_cmap(cmap)
    assert "<0003> <0020>" in out and "<0010> <002d>" in out
    assert "<0020> <0022> [<00ac> <002d> <00ae>]" in out                    # (a range: same line count)
    assert "[<0041> <002d>]" in out
    assert out.count("\n") == cmap.count("\n")                              # (the block counts stay right)
    assert pe._plain_cmap("1 beginbfchar\n<0003> <0041>\nendbfchar\n") == "1 beginbfchar\n<0003> <0041>\nendbfchar\n"


def test_compare_reads_a_pdf_as_it_looks(tmp_path, shared, monkeypatch):
    orig = tmp_path / "original.pdf"
    _doc(LINE + " invalid. Rs 50/- only").save(str(orig))
    # an edit made with 2.42.1 (soft hyphens in the text layer) that removed two words
    monkeypatch.setattr(pe, "font_for", lambda *a, **k: shared)
    d = fitz.open(str(orig))
    b = pe.text_blocks(d, 0)[0]
    pe.replace_text.__wrapped__(d, b, b.text.replace(" invalid.", ""))
    yours = tmp_path / "yours.pdf"
    d.save(str(yours))
    res = pt.compare(str(orig), str(yours), visual=False)
    assert [(c.kind, c.old_text) for c in res.changes] == [("deleted", "invalid.")]   # (N-85 & co. not "changed")
    assert res.summary().startswith("0 added, 1 removed, 0 changed")
    assert pt.plain_words("N\xad85,") == ["N-85,"] and pt.plain_words("No:\xa0N-85") == ["No:", "N-85"]
    assert pt.plain_words("ﬁle") == ["file"]


@pytest.fixture
def cmp(app, tmp_path):  # noqa: F811
    from udp import config
    from udp.gui import pdf_page as gp
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    pump(app, 0.1)
    yield pg
    pg.close()


def test_original_and_your_version(app, cmp, tmp_path):  # noqa: F811
    orig = tmp_path / "Deed.pdf"
    _doc(LINE + " invalid.").save(str(orig))
    yours = tmp_path / "Deed - Copy.pdf"
    _doc(LINE).save(str(yours))
    cmp.current_pdf = str(yours)                                 # (the PDF you were working on…)
    t = cmp.show_tool("compare")
    assert t.new.path == str(yours) and not t.old.path            # (…is "your version")
    t.old.set(str(orig))
    os.utime(str(orig), (time.time(), time.time()))
    os.utime(str(yours), (time.time() - 3600, time.time() - 3600))
    t._check_order()
    assert t.order_note.isVisible() and "wrong way round" in t.order_note.text()   # (the original looks newer)
    t.swap()
    assert t.old.path == str(yours) and t.new.path == str(orig) and not t.order_note.isVisible()
    t.swap()
    res = pt.compare(t.old.path, t.new.path, visual=False)
    t._pair = (res.old, res.new)
    t._pw = ("", "")
    t._show(res)
    items = [t.changes.item(i).text() for i in range(t.changes.count())]
    assert items and "Removed: invalid." in items[0]


def test_the_old_name_is_gone_from_the_window_and_the_messages():
    src = (ROOT / "udp" / "gui" / "main_window.py").read_text(encoding="utf-8")
    assert "Downloader Pro" not in src
    menu = "Save this article (PDF / e-book)"
    assert menu in (ROOT / "browser_extension" / "background.js").read_text(encoding="utf-8")
    assert menu in article.BOT_WALL_MESSAGE


def test_both_versions_zoom_and_scroll_together(app, cmp, tmp_path):  # noqa: F811
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    _doc(LINE + " invalid.").save(str(a))
    _doc(LINE).save(str(b))
    t = cmp.show_tool("compare")
    t.old.set(str(a))
    t.new.set(str(b))
    res = pt.compare(str(a), str(b), visual=False)
    t._pair, t._pw = (res.old, res.new), ("", "")
    t._show(res)
    pump(app, 0.2)
    assert t.sync.text() == "Move together"
    t.vold.set_zoom(2.0)                                         # (zoom into the original…)
    pump(app, 0.2)
    assert abs(t.vnew.zoom_factor() - 2.0) < 0.01                # (…your version zooms too)
    t.vnew.step_zoom(1)                                          # (and the other way round)
    pump(app, 0.2)
    assert abs(t.vold.zoom_factor() - t.vnew.zoom_factor()) < 0.01
    sa, sb = t.vold.area.verticalScrollBar(), t.vnew.area.verticalScrollBar()
    assert sa.maximum() > 0
    sa.setValue(sa.maximum() // 2)
    pump(app, 0.1)
    assert abs(sb.value() - sb.maximum() // 2) <= 2              # (the same part of the page)
    t.vold.set_zoom(0)                                           # (fit width: both)
    pump(app, 0.2)
    assert t.vnew.zoom.currentData() in (0, 0.0)
    t.sync.setChecked(False)                                     # (off: each on its own)
    t.vold.set_zoom(1.5)
    pump(app, 0.2)
    assert t.vnew.zoom.currentData() in (0, 0.0)
