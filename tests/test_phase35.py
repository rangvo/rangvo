"""Phase 35: what scanner apps (NAPS2, VueScan, OSS Document Scanner) have that Scan & enhance lacked – print the
scanned pages, open them in Edit text & pictures, scan area and both sides, blank pages, interleaving for manual
two-sided scanning, an open book split in two, straightening, a password on saved PDFs."""
import os

from .test_phase34 import _scan_tool, app, wait  # noqa: F401  (app: the shared Qt fixture)


def test_blank_pages_interleave_and_book_halves():
    import cv2
    import numpy as np
    from udp import docscan as ds
    rng = np.random.default_rng(0)
    blank = np.clip(np.full((1754, 1240, 3), 238, np.float32) + rng.normal(0, 4, (1754, 1240, 3)), 0, 255)
    blank = blank.astype(np.uint8)
    blank[:, :20] = 40                                                   # the sheet's shadow at an edge
    for _ in range(25):                                                  # a few specks of dust
        x, y = rng.integers(100, 1100), rng.integers(100, 1600)
        blank[y:y + 2, x:x + 2] = 30
    assert ds.is_blank(blank)
    text = blank.copy()
    cv2.putText(text, "Only one short line of text", (150, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (20, 20, 20), 2)
    assert not ds.is_blank(text)                                         # one line is enough to keep a page
    assert ds.interleave([1, 2, 3, 6, 5, 4]) == [1, 4, 2, 5, 3, 6]       # backs scanned after turning the stack
    assert ds.interleave([1, 2, 3, 4, 5, 6], backs_reversed=False) == [1, 4, 2, 5, 3, 6]
    assert ds.interleave([1, 2, 3, 5, 4]) == [1, 4, 2, 5, 3]             # an odd page count
    left, right = ds.halves([[0.1, 0.0], [0.9, 0.02], [0.92, 1.0], [0.08, 0.98]])
    assert left[1] == [0.5, 0.01] and right[0] == [0.5, 0.01] and right[2] == [0.92, 1.0]


def test_straighten_sets_a_crooked_page_straight(tmp_path):
    import cv2
    import numpy as np
    from udp import docscan as ds
    page = np.full((1400, 1000, 3), 245, np.uint8)
    for y in range(150, 1300, 45):
        cv2.putText(page, "a line of text to measure the lean", (80, y), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
    m = cv2.getRotationMatrix2D((500, 700), 3.0, 1.0)
    crooked = cv2.warpAffine(page, m, (1000, 1400), borderValue=(245, 245, 245))
    cv2.imwrite(str(tmp_path / "c.png"), crooked)
    gray = lambda img: cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)            # noqa: E731
    assert abs(ds.skew_angle(gray(ds.render(ds.Page(src=str(tmp_path / "c.png")))))) > 2
    assert abs(ds.skew_angle(gray(ds.render(ds.Page(src=str(tmp_path / "c.png"), straighten=True))))) < 0.6


def test_scan_area_and_both_sides_reach_the_scanner(monkeypatch, tmp_path):
    from udp import escl, scanner
    seen = []
    monkeypatch.setattr(scanner, "available", lambda: True)
    monkeypatch.setattr(scanner, "_run_script", lambda args, timeout=0: seen.append(args) or "")
    scanner.scan(str(tmp_path), "flatbed", 300, "gray", area="a4")
    a = dict(zip(seen[0][::2], seen[0][1::2]))
    assert a["-AreaW"] == "210.0" and a["-AreaH"] == "297.0" and "-Duplex" not in a
    try:
        scanner.scan(str(tmp_path), "feeder", 300, "gray", duplex=True)
    except scanner.ScanError:
        pass                                                               # (nothing scanned: "feeder empty")
    b = dict(zip(seen[1][::2], seen[1][1::2]))
    assert b["-Duplex"] == "1" and "-AreaW" not in b                     # whole glass: no area sent
    scanner.scan(str(tmp_path), "dialog", 300, "colour", area="a4")
    assert "-AreaW" not in seen[2]                                       # the scan window has its own area choice
    xml = escl._settings_xml("Feeder", 300, "Grayscale8", "image/png", True, (215.9, 279.4)).decode()
    assert "<pwg:Width>2550</pwg:Width>" in xml and "<pwg:Height>3300</pwg:Height>" in xml
    assert "<scan:Duplex>true</scan:Duplex>" in xml
    assert "<pwg:Width>2480</pwg:Width>" in escl._settings_xml("Platen", 300, "RGB24", "image/png", False).decode()
    assert "Win32" not in "".join(map(str, seen))


def test_scanned_pages_can_be_printed_edited_and_locked(app, settings, tmp_path, monkeypatch):
    import pymupdf as fitz
    from udp.gui import printing, scan_tool
    page, t = _scan_tool(app, settings, tmp_path, 3)
    printed = []
    monkeypatch.setattr(printing, "print_document", lambda parent, doc, cur=0, title="", printer=None:
                        printed.append(doc.page_count) or doc.page_count)
    page.print_current()                                                 # Ctrl+P on Scan & enhance
    assert wait(app, lambda: printed == [3]) and "Sent 3 page(s)" in t.result.msg.text()
    t.folder.setText(str(tmp_path / "Scans"))
    t.pattern.setText("Letter {n}")
    t.to_edit()                                                          # → Edit text & pictures
    assert wait(app, lambda: page.current_tool() == "edit")
    ed = page.tools["edit"]
    assert wait(app, lambda: ed.session is not None and ed.session.doc.page_count == 3)
    assert os.path.basename(ed.session.path) == "Letter 001.pdf" and len(t.pages) == 3
    # a password on saved PDFs
    from PySide6.QtWidgets import QInputDialog
    answers = iter([("s3cret", True), ("s3cret", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: next(answers))
    page.show_tool("scan")
    t.lock_b.setChecked(True)
    assert t._pdf_password == "s3cret"
    out = str(tmp_path / "locked.pdf")
    t._write([scan_tool.ds.Page(**p.to_dict()) for p in t.pages], "pdf", out)
    assert wait(app, lambda: "Saved locked.pdf" in t.result.msg.text())
    d = fitz.open(out)
    assert d.needs_pass and d.authenticate("s3cret") and d.page_count == 3
    t.lock_b.setChecked(False)
    assert t._pdf_password == ""


def test_list_changes_interleave_split_blank_and_undo(app, settings, tmp_path):
    import cv2
    import numpy as np
    page, t = _scan_tool(app, settings, tmp_path, 4)
    srcs = [p.src for p in t.pages]
    t._interleave(True)
    assert [p.src for p in t.pages] == [srcs[0], srcs[3], srcs[1], srcs[2]]
    t._undo_list()
    assert [p.src for p in t.pages] == srcs
    t.list.setCurrentRow(1)
    t._split_book()
    assert len(t.pages) == 5 and t.pages[1].quad[1][0] == 0.5 and t.pages[2].quad[0][0] == 0.5
    t._undo_list()
    blank = str(tmp_path / "blank.png")
    cv2.imwrite(blank, np.full((1754, 1240, 3), 240, np.uint8))
    t.add_pictures([blank], preset="auto", crop=False)
    assert wait(app, lambda: len(t.pages) == 5)
    t._remove_blank()
    assert wait(app, lambda: len(t.pages) == 4) and "Took out 1 blank page(s): 5" in t.result.msg.text()
    t.blank_new.setChecked(True)
    t.add_pictures([blank], preset="auto", scanned=True)                 # a blank scan is left out at once
    assert wait(app, lambda: "1 blank page(s) left out" in t.result.msg.text()) and len(t.pages) == 4
    t._reverse()
    assert t.pages[0].src == srcs[3]
