"""Phase 70: Scan & enhance – the Eraser (white by default, the dropper beside it, Heal on right-click); Cut to the
paper by hand (four corners, normal or perspective, only the cut part or the page size; small things on the lid such
as cards are found now); Merge pages (one under the other or side by side, a gap, no sheet or A4 / Letter / Legal) in
place of Phase 68's ID card; every new page starts as scanned (Original); a compact Look list."""
import os
import time

import cv2
import numpy as np
import pytest

from udp import docscan as ds
from udp import page_merge

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


def glass(card_col, angle=0.0, lid=(250, 250, 248), at=(2600, 900), size=(3508, 2480)):
    """A 300-dpi scan of the whole glass with a card (85.6 × 54 mm = 1011 × 638 px) lying on it."""
    H, W = size
    img = np.full((H, W, 3), lid, np.float32) + np.random.default_rng(1).normal(0, 3, (H, W, 3))
    rect = ((at[1] + 1011 / 2, at[0] + 638 / 2), (1011, 638), angle)
    pts = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [pts + 4], (225, 225, 222))                       # its shadow
    cv2.fillPoly(img, [pts], card_col)
    cv2.putText(img, "GOVERNMENT OF INDIA", (at[1] + 80, at[0] + 200), cv2.FONT_HERSHEY_SIMPLEX, 2, (90, 80, 80), 4)
    return np.clip(img, 0, 255).astype(np.uint8), pts


# ------------------------------------------------------------------ finding a card on the lid
@pytest.mark.parametrize("colour,angle", [((232, 214, 222), 0), ((232, 214, 222), 3), ((120, 60, 20), -2)])
def test_a_card_on_the_lid_is_found(colour, angle):
    img, pts = glass(colour, angle)
    q = ds.find_paper(img)
    assert q is not None
    H, W = img.shape[:2]
    got = np.array([[x * W, y * H] for x, y in q])
    assert np.abs(got - ds._order(pts.astype(np.float32))).max() < 15


def test_writing_is_never_taken_for_a_card():
    page = np.full((3508, 2480, 3), 245, np.uint8)
    for i in range(40):
        cv2.putText(page, f"Some line of text on a normal page of a letter {i}", (150, 200 + i * 75),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.6, (40, 40, 40), 3)
    assert ds.find_object(page) is None
    full = np.full((800, 600, 3), 200, np.uint8)                         # nothing even at the border: no lid
    full[:, :300] = 40
    assert ds.find_object(full) is None


# ------------------------------------------------------------------ the two cuts
def test_normal_and_perspective_cuts_and_keeping_the_page_size():
    img, pts = glass((232, 214, 222), 3)
    H, W = img.shape[:2]
    q = [[float(x) / W, float(y) / H] for x, y in ds._order(pts.astype(np.float32))]
    persp = ds.apply_cut(img, q, "perspective")
    assert abs(persp.shape[1] - 1011) < 15 and abs(persp.shape[0] - 638) < 15      # set straight: the card's size
    normal = ds.apply_cut(img, q, "normal")
    x0, y0, x1, y1 = ds.quad_box(q, W, H)
    assert normal.shape[:2] == (y1 - y0, x1 - x0) and normal.shape[1] > persp.shape[1]   # the rectangle around it
    assert (normal == img[y0:y1, x0:x1]).all()                          # nothing bent – the very pixels
    keep = ds.apply_cut(img, q, "normal", keep_page=True)
    assert keep.shape == img.shape and (keep[:100, :100] == 255).all() and (keep[y0:y1, x0:x1] == normal).all()
    keep_p = ds.apply_cut(img, q, "perspective", keep_page=True)
    assert keep_p.shape == img.shape and (keep_p[:100, :100] == 255).all()
    cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
    assert keep_p[cy, cx].tolist() != [255, 255, 255]                  # the card sits where it was
    # a page keeps these in its record and renders them
    p = os.path.join(os.path.dirname(__file__), "_p70.png")
    cv2.imwrite(p, img)
    try:
        page = ds.Page(src=p, quad=q, cut="normal", keep_page=False)
        assert ds.render(page).shape[:2] == normal.shape[:2]
        assert ds.Page(**page.to_dict()).cut == "normal"
    finally:
        os.remove(p)


# ------------------------------------------------------------------ merging pages
def test_merging_pages():
    front = np.full((638, 1011, 3), (40, 120, 200), np.uint8)            # 300 dpi: 85.6 × 54 mm
    back = np.full((638, 1011, 3), (60, 160, 90), np.uint8)
    out, dpi = page_merge.merge([front, back], [300, 300], False, 5.0, "")
    gap = round(5 / 25.4 * 300)
    m = round(page_merge.MARGIN_MM / 25.4 * 300)
    assert dpi == 300 and out.shape[:2] == (638 * 2 + gap + 2 * m, 1011 + 2 * m)
    assert (out[m + 638 + gap // 2, m + 500] == 255).all()               # the white gap between them
    side, _d = page_merge.merge([front, back], [300, 300], True, 10.0, "")
    assert side.shape[1] == 1011 * 2 + round(10 / 25.4 * 300) + 2 * m
    a4, _d = page_merge.merge([front, back], [300, 300], False, 5.0, "a4")
    assert a4.shape[:2] == (round(297 / 25.4 * 300), round(210 / 25.4 * 300))
    cols = np.where((a4 != 255).any(axis=2).any(axis=0))[0]
    assert abs((cols.max() - cols.min() + 1) - 1011) <= 2                # real size on the sheet, centred
    assert abs(cols.min() - (a4.shape[1] - 1011) // 2) <= 2
    wide, _d = page_merge.merge([front, back, front], [300, 300, 300], True, 5.0, "a4")
    assert wide.shape[1] > wide.shape[0]                                 # side by side on A4: the sheet turned
    big = np.full((4000, 3000, 3), 90, np.uint8)
    fit, _d = page_merge.merge([big, big], [300, 300], False, 5.0, "letter")
    assert fit.shape[:2] == (round(279.4 / 25.4 * 300), round(215.9 / 25.4 * 300))   # made smaller to fit
    mixed, d = page_merge.merge([front, cv2.resize(back, (2022, 1276))], [300, 600], False, 0, "")
    assert d == 600 and mixed.shape[1] == 2022 + 2 * round(page_merge.MARGIN_MM / 25.4 * 600)   # real sizes kept


# ------------------------------------------------------------------ in Scan & enhance
def _tool(app, settings, tmp_path, n=2):
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    page.resize(1500, 900)
    page.show()
    t = page.show_tool("scan")
    paths = []
    for i in range(n):
        img, _pts = glass((232, 214, 222) if i == 0 else (214, 226, 232), 3 if i == 0 else -2)
        p = str(tmp_path / f"side{i}.png")
        cv2.imwrite(p, img)
        paths.append(p)
    return page, t, paths


def test_new_pages_start_as_scanned_and_the_looks_are_compact(app, settings, tmp_path):  # noqa: F811
    page, t, paths = _tool(app, settings, tmp_path, 1)
    t.auto_crop.setChecked(False)
    t.add_pictures(paths)
    assert wait(app, lambda: len(t.pages) == 1, 20)
    assert t.pages[0].preset == "original"
    assert t.looks.height() <= 140 and t.looks.count() == len(ds.PRESETS)
    assert [t.looks.item(i).text() for i in range(2)] == ["Original", "Auto"]
    assert "recommended" in t.looks.item(1).toolTip()
    t.list.setCurrentRow(0)
    assert wait(app, lambda: t.canvas.pix is not None, 20)
    pump(app, 0.5)
    assert all(t.looks.item(i).icon().isNull() for i in range(t.looks.count()))   # no pictures made any more
    page.close()


def test_the_eraser_white_dropper_and_heal(app, settings, tmp_path):  # noqa: F811
    from udp.gui import scan_tool
    page, t, paths = _tool(app, settings, tmp_path, 1)
    t._append([ds.Page(src=paths[0])])
    t.list.setCurrentRow(0)
    assert wait(app, lambda: t.canvas.pix is not None, 20)
    assert t.erase_b.text() == "Eraser" and t.brush_mode == "white" and not hasattr(t, "w_mode")
    assert not [c for c in t.findChildren(scan_tool.QComboBox) if c.findData("paper") >= 0]   # no drop-down
    t.erase_b.setChecked(True)
    t._stroke([[0.1, 0.1], [0.2, 0.1]], 0.01)
    assert t.pages[0].strokes[-1]["mode"] == "white"
    t._start_pick()
    t._picked(0.05, 0.05)                                               # the lid's colour
    assert t.brush_mode == "colour" and t.picked_bgr[0] > 230
    t._stroke([[0.3, 0.3]], 0.01)
    assert t.pages[0].strokes[-1]["mode"] == "colour"
    t._set_brush("heal")                                                # (the Eraser's right-click)
    assert "filled from around" in t.canvas.message
    t._stroke([[0.4, 0.4]], 0.01)
    assert t.pages[0].strokes[-1]["mode"] == "heal"
    page.close()


def test_cut_by_hand_normal_perspective_page_size(app, settings, tmp_path):  # noqa: F811
    page, t, paths = _tool(app, settings, tmp_path, 1)
    t._append([ds.Page(src=paths[0], dpi=300)])
    t.list.setCurrentRow(0)
    assert wait(app, lambda: t.canvas.pix is not None, 20)
    pg = t.pages[0]
    t._crop()                                                          # 1st press: the corners appear
    assert t.canvas.cropping and t.cut_box.isVisible() and t.crop_b.text() == "Apply the cut"
    assert wait(app, lambda: t.canvas.crop_quad is not None, 20)
    found = [list(q) for q in t.canvas.crop_quad]
    assert 0.3 < found[0][0] < 0.4 and 0.7 < found[0][1] < 0.76        # the card, found on the white lid
    # dragging a corner (perspective: only that corner moves)
    t.canvas._move_corner(2, [found[2][0] + 0.01, found[2][1] + 0.01])
    assert t.canvas.crop_quad[1] == found[1]
    # normal: the corners stay square to the page; dragging one moves its neighbours along
    t.cut_kind.setCurrentIndex(t.cut_kind.findData("normal"))
    q = t.canvas.crop_quad
    assert q[0][1] == q[1][1] and q[1][0] == q[2][0] and q[2][1] == q[3][1] and q[3][0] == q[0][0]
    t.canvas._move_corner(0, [0.30, 0.70])
    q = t.canvas.crop_quad
    assert q[1][1] == 0.70 and q[3][0] == 0.30
    t.cut_keep.setCurrentIndex(t.cut_keep.findData("page"))
    t._crop()                                                          # 2nd press: applied
    assert not t.canvas.cropping and not t.cut_box.isVisible()
    assert pg.cut == "normal" and pg.keep_page and pg.quad[0] == [0.30, 0.70]
    assert ds.render(pg).shape[:2] == ds.original(pg.src).shape[:2]    # the page size kept
    assert t.crop_b.text() == "Change the cut"
    # Esc / Cancel leaves the cut as it was; Whole picture removes it
    t._crop()
    assert wait(app, lambda: t.canvas.crop_quad is not None, 10)
    t.canvas._move_corner(0, [0.0, 0.0])
    t._end_cut(apply=False)
    assert pg.quad[0] == [0.30, 0.70]
    t._crop()
    t._cut_whole()
    assert pg.quad is None and not t.canvas.cropping
    page.close()


def test_merge_pages_replaces_the_id_card(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import scan_tool
    page, t, paths = _tool(app, settings, tmp_path, 2)
    assert not hasattr(t, "id_b") and t.merge_b.text() == "Merge pages"
    t._merge_pages()                                                   # nothing selected: it says how
    assert "Select the pages to merge" in t.result.msg.text()
    a, b = ds.Page(src=paths[0], dpi=300), ds.Page(src=paths[1], dpi=300)
    a.quad = ds.find_paper(ds.original(a.src))
    b.quad = ds.find_paper(ds.original(b.src))
    t._append([a, b])
    t.list.selectAll()
    monkeypatch.setattr(scan_tool.MergeDialog, "exec", lambda self: True)
    monkeypatch.setattr(scan_tool.MergeDialog, "values", lambda self: (False, 5.0, "a4"))
    t._merge_pages()
    assert wait(app, lambda: len(t.pages) == 1, 20)
    new = t.pages[0]
    assert new.dpi == 300 and new.preset == "original"
    img = ds.original(new.src)
    assert img.shape[:2] == (round(297 / 25.4 * 300), round(210 / 25.4 * 300))   # an A4 sheet
    rows = np.where((img < 235).any(axis=2).any(axis=1))[0]
    assert rows.max() - rows.min() > 2 * 600                           # two cards, one under the other
    t._undo_list()
    assert len(t.pages) == 2
    monkeypatch.undo()
    dlg = scan_tool.MergeDialog(t, 2)                                  # the real window's choices
    assert dlg.values() == (False, 5.0, "")
    pump(app, 1.0)
    page.close()


def test_edit_has_no_id_card_any_more(app, settings, tmp_path):  # noqa: F811
    from udp.gui.pdf_page import PdfToolsPage
    from .test_phase34 import make
    page = PdfToolsPage(settings)
    page.show()
    ed = page.show_tool("edit")
    ed.open_path(make(tmp_path / "a.pdf", 2))
    pump(app, 0.3)
    texts = [a.text() for a in ed.pages.insert_b.menu().actions()]
    assert not [x for x in texts if "ID card" in x] and not hasattr(ed.pages, "id_card")
    with pytest.raises(ImportError):
        __import__("udp.idcard")
    page.close()
    time.sleep(0.1)
