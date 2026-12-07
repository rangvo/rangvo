"""Phase 71: Scan & enhance – the progress bar stops after Merge pages; a cut can be cancelled (✕, Esc) and taken back
(Ctrl+Z – any change to a page, step by step); Neutral colours off for new scans and no longer over-saturating;
PDF Tools' tool groups can stay open (the owner's choice, remembered)."""
import cv2
import numpy as np

from udp import docscan as ds

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)
from .test_phase70 import _tool, glass


# ------------------------------------------------------------------ Neutral colours
def test_neutral_colours_leaves_coloured_things_alone_and_fixes_a_real_cast():
    card = np.full((640, 1010, 3), (215, 200, 170), np.uint8)           # a pale blue card, cut: no paper on it
    cv2.putText(card, "INCOME TAX DEPARTMENT", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (60, 40, 40), 3)
    assert (ds.neutral_colours(card) == card).all()
    sky = np.full((800, 600, 3), (235, 205, 190), np.uint8)              # a strong tint: the paper's own colour
    assert (ds.neutral_colours(sky) == sky).all()
    page = np.full((1600, 1200, 3), (228, 222, 236), np.uint8)           # a pink scanner cast on white paper
    for y in range(120, 1500, 45):
        cv2.putText(page, "a line of text on the page", (60, y), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (40, 40, 40), 2)
    out = ds.neutral_colours(page)
    p = out[5:40, 5:40].reshape(-1, 3).mean(axis=0)
    assert p.max() - p.min() < 3 and p.mean() > 240                      # neutral (float32 sums used to drift)
    photo = page.copy()
    photo[300:700, 300:900] = (40, 160, 230)                              # an orange photo on that page
    o = ds.neutral_colours(photo)[500, 600].astype(int)
    assert np.abs(o - [40, 160, 230]).max() <= 0.12 * 230 + 12            # at most ± 12 % (and the lift)


def test_new_scans_start_without_neutral_colours(app, settings, tmp_path):  # noqa: F811
    page, t, paths = _tool(app, settings, tmp_path, 1)
    t.add_pictures(paths, scanned=True)
    assert wait(app, lambda: len(t.pages) == 1, 20)
    assert not t.pages[0].neutral
    page.close()


# ------------------------------------------------------------------ the progress bar after merging
def test_the_progress_bar_stops_after_merging(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import scan_tool
    page, t, paths = _tool(app, settings, tmp_path, 2)
    t._append([ds.Page(src=paths[0], dpi=300), ds.Page(src=paths[1], dpi=300)])
    t.list.selectAll()
    monkeypatch.setattr(scan_tool.MergeDialog, "exec", lambda self: True)
    monkeypatch.setattr(scan_tool.MergeDialog, "values", lambda self: (False, 5.0, ""))
    t._merge_pages()
    assert t.result.prog.isVisible()                                     # (while merging)
    assert wait(app, lambda: len(t.pages) == 1, 20)
    pump(app, 0.2)
    assert not t.result.prog.isVisible() and "merged" in t.result.msg.text()
    page.close()


# ------------------------------------------------------------------ cancel and undo
def test_a_cut_can_be_cancelled_and_taken_back(app, settings, tmp_path):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    page, t, paths = _tool(app, settings, tmp_path, 1)
    t._append([ds.Page(src=paths[0], dpi=300)])
    t.list.setCurrentRow(0)
    assert wait(app, lambda: t.canvas.pix is not None, 20)
    pg = t.pages[0]
    assert pg.quad is None
    t._crop()                                                            # pressed by mistake …
    assert t.canvas.cropping and not t.cut_cancel.icon().isNull()        # … the ✕ Cancel is there
    t.canvas.setFocus()
    QTest.keyClick(t.canvas, Qt.Key_Z, Qt.ControlModifier)               # … Ctrl+Z cancels it
    pump(app, 0.1)
    assert not t.canvas.cropping and pg.quad is None
    t._crop()
    assert wait(app, lambda: t.canvas.crop_quad is not None, 20)
    t._crop()                                                            # applied
    assert pg.quad is not None
    t.undo()                                                             # Ctrl+Z after applying: the cut is gone
    assert pg.quad is None and "Undone" in t.result.msg.text()
    # every kind of change, one step at a time
    t._set_preset("bw")
    t._rotate(1)
    t.erase_b.setChecked(True)
    t._stroke([[0.2, 0.2]], 0.01)
    t.black.setValue(20)
    t.black.setValue(30)                                                 # (one slider move = one step)
    assert (pg.preset, pg.rot, len(pg.strokes), pg.black) == ("bw", 1, 1, 30)
    t.undo()
    assert pg.black == 0 and len(pg.strokes) == 1
    t.undo()
    assert pg.strokes == []
    t.undo()
    assert pg.rot == 0
    t.undo()
    assert pg.preset == "original"
    t.undo()
    assert "Nothing to undo" in t.result.msg.text()
    page.close()


def test_ctrl_z_brings_merged_pages_back_when_the_page_has_no_changes(app, settings, tmp_path, monkeypatch):  # noqa: F811,E501
    from udp.gui import scan_tool
    page, t, paths = _tool(app, settings, tmp_path, 2)
    t._append([ds.Page(src=paths[0], dpi=300), ds.Page(src=paths[1], dpi=300)])
    t.list.selectAll()
    monkeypatch.setattr(scan_tool.MergeDialog, "exec", lambda self: True)
    monkeypatch.setattr(scan_tool.MergeDialog, "values", lambda self: (True, 5.0, ""))
    t._merge_pages()
    assert wait(app, lambda: len(t.pages) == 1, 20)
    t.undo()
    assert len(t.pages) == 2
    page.close()


# ------------------------------------------------------------------ tool groups
def test_tool_groups_stay_open_by_choice(app, settings, tmp_path):  # noqa: F811
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    assert config.Settings().pdf_groups_open is True
    page = PdfToolsPage(settings)
    page.resize(1300, 800)
    page.show()
    pump(app, 0.2)
    nav = page.nav
    opened = lambda: [g.isExpanded() for g in nav.groups]                # noqa: E731
    assert page.keep_groups.isChecked() and opened() == [True, False, False, False]
    nav._clicked(nav.groups[1])
    nav._clicked(nav.groups[3])
    assert opened() == [True, True, False, True]                         # Edit stays open with Convert and Security
    page.show_tool("scan")
    assert opened() == [True, True, False, True]
    page.keep_groups.setChecked(False)                                   # one at a time: only the tool's group stays
    assert opened() == [False, True, False, False] and settings.pdf_groups_open is False
    nav._clicked(nav.groups[2])
    assert opened() == [False, False, True, False]
    page.close()
    again = PdfToolsPage(settings)                                       # remembered
    assert not again.keep_groups.isChecked() and not again.nav.keep_open
    again.keep_groups.setChecked(True)
    again.close()
    assert page.nav.minimumSizeHint().width() > 0 and page.minimumSizeHint().width() <= 1110   # (laptop width)
    glass  # noqa: B018  (shared helper imported for the other tests)
