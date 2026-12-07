"""Phase 73: the two bugs of the owner's ration-card scan – documents lying on a scanned sheet are objects of their
own, and a click on empty space clears the selection. (The design changes first made in this phase were undone at the
owner's word: "Please dont work on UI".)"""
import io

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image
from PySide6.QtCore import Qt

from udp import page_objects as po
from udp import pdf_edit as pe

from .test_phase34 import _open, app, pump  # noqa: F401  (app: the shared Qt fixture)


# ------------------------------------------------------------------ documents on a scanned sheet
def _sheet(cards=True, text=True, tint=(205, 228, 236)):
    W, H = 1240, 1754                                    # an A4 page scanned at 150 dpi, a little grey paper
    img = np.full((H, W, 3), (246, 246, 244), np.uint8)
    if cards:                                            # two pale-blue cards (the front and back of a ration card)
        for (x, y) in ((330, 120), (330, 700)):
            cv2.rectangle(img, (x, y), (x + 620, y + 500), tint, -1)
            for i in range(12):
                cv2.putText(img, "RATION CARD NO 2374 HOLDER NAME", (x + 20, y + 40 + i * 38), 0, 0.8,
                            (60, 60, 70), 2)
    if text:
        for i in range(10):
            cv2.putText(img, "A line of ordinary printed text on the page", (80, 1300 + i * 40), 0, 1.0,
                        (30, 30, 30), 2)
    return img


def _scan_pdf(img, path=None):
    b = io.BytesIO()
    Image.fromarray(img).save(b, "JPEG", quality=85)
    d = fitz.open()
    d.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), stream=b.getvalue())
    if path:
        d.save(str(path))
        return str(path)
    return d


def test_documents_lying_on_a_scanned_sheet_are_objects():
    d = _scan_pdf(_sheet())
    found = sorted(po.scan_pictures(d, 0), key=lambda s: s.rect[1])
    assert len(found) == 2
    for sp, top in zip(found, (120, 700)):              # where the cards are (150 dpi → points: × 72 / 150)
        r = fitz.Rect(sp.rect)
        assert abs(r.x0 - 330 * 72 / 150) < 6 and abs(r.y0 - top * 72 / 150) < 6
        assert abs(r.width - 620 * 72 / 150) < 10 and abs(r.height - 500 * 72 / 150) < 10
    assert po.scan_pictures(_scan_pdf(_sheet(cards=False)), 0) == []          # a page of text: nothing
    assert po.scan_pictures(_scan_pdf(_sheet(tint=(246, 246, 244))), 0) == []  # white on white: no edge to see


def test_a_click_on_empty_space_clears_the_selection(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, _scan_pdf(_sheet(), tmp_path / "ration.pdf"))
    c = ed.view.canvas
    ed._clicked(300, 150)                                 # on the first card
    assert isinstance(ed.sel, po.ScanPicture)
    ed._clicked(40, 40)                                   # on the scan's paper: empty space
    assert ed.sel is None
    ed._clicked(300, 150)
    ed.view.sheet.clicked_outside.emit()                  # beside the page
    assert ed.sel is None
    shown = []
    ed._run_menu = lambda m, _p: shown.append({a.text().split("\t")[0]: a for a in m.actions()})
    ed._menu_at(40, 40, c.mapToGlobal(c.rect().center()))    # right-click on the paper: the whole scan offered
    assert "Select the whole scanned page" in shown[-1]
    shown[-1]["Select the whole scanned page"].trigger()
    assert isinstance(ed.sel, pe.ImageItem) and ed._backdrop(ed.sel)
    names = [ed.obj_list.item(i).text() for i in range(ed.obj_list.count())]
    assert sum("scan" in n.lower() or "photo" in n.lower() or "area" in n.lower() for n in names) >= 2
    page.close()
