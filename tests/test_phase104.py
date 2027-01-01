"""Phase 104 – fill and repair: a scan's area filled like the paper around it (LaMa when installed), stains taken
out of a scan's paper with the writing kept, typed words drawn into the scan at its softness (and still found by
search), the scan's font named, Copy / Paste look keys, the Link Grabber reading a page through the browser, the
typing box in its own module."""
from __future__ import annotations

import json
import os
import threading
import time
from multiprocessing import Pipe

import numpy as np
import pymupdf as fitz
import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


# ------------------------------------------------------------------ a made-up scan: shaded paper, text, a stain
def _paper(w=600, h=400, stain=True):
    import cv2
    yy, xx = np.mgrid[0:h, 0:w]
    a = np.zeros((h, w, 3), np.float32)
    a[:] = (236, 230, 214)
    a *= (0.8 + 0.2 * (xx / w))[:, :, None]                            # a scanner's shadow on the left
    a += np.random.default_rng(3).normal(0, 3, a.shape)
    for i in range(7):
        cv2.putText(a, "The respondent shall appear on Monday", (30, 40 + 50 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                    (35, 32, 40), 2, cv2.LINE_AA)
    if stain:
        ring = np.sqrt((xx - 420.0) ** 2 + (yy - 200.0) ** 2)
        s = np.exp(-((ring - 90) ** 2) / 250.0) * 0.35
        a *= 1 - s[:, :, None] * np.array([0.25, 0.45, 0.75])[None, None, :]
    return np.clip(a, 0, 255).astype(np.uint8)


def test_paper_fill_carries_the_shading_and_grain_not_a_flat_patch():
    from udp import scan_fill as sf
    a = _paper(stain=False)
    box = (40, 120, 330, 200)
    out = sf.fill(a, box, use_model=False)
    assert (out[:box[1]] == a[:box[1]]).all() and (out[box[3]:] == a[box[3]:]).all()     # only the area changes
    inside = out[box[1]:box[3], box[0]:box[2]].astype(float).mean(axis=2)
    assert inside.min() > 150                                             # no ink smeared in
    left, right = inside[:, :40].mean(), inside[:, -40:].mean()
    assert right - left > 8                                               # the shadow goes on across it
    assert inside.std() > 1.0                                             # grain, not one flat colour


def test_stains_go_and_the_writing_stays():
    from udp import scan_fill as sf
    a = _paper()
    c = sf.clean_stains(a)
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]]
    rim = (np.abs(np.sqrt((xx - 420.0) ** 2 + (yy - 200.0) ** 2) - 90) < 5) & (a.mean(axis=2) > 140)
    clean = (a.mean(axis=2) > 150) & ~rim & (xx > 520)
    assert c[rim][:, 2].mean() > a[rim][:, 2].mean() + 25                 # the coffee ring's yellow is gone
    assert abs(c[rim][:, 2].mean() - c[clean][:, 2].mean()) < 12
    ink_before = np.percentile(a.mean(axis=2), 1)
    assert np.percentile(c.mean(axis=2), 1) < ink_before + 20             # the letters stay dark


def test_stains_and_fill_on_a_scanned_page(tmp_path):
    import cv2

    from udp import page_objects as po
    path = tmp_path / "p.png"
    cv2.imwrite(str(path), _paper()[:, :, ::-1])
    doc = fitz.open()
    p = doc.new_page(width=300, height=200)
    p.insert_image(p.rect, filename=str(path))
    assert po.scan_base(doc, 0) is not None
    assert po.clean_stains(doc, 0) == "changed" and len(doc[0].get_images()) == 1     # (in place, no patch)
    po.fill_area(doc, 0, (20, 60, 160, 100))
    assert po.last_route == "changed"


def test_the_fill_model_is_a_part_with_its_own_checks(monkeypatch, tmp_path):
    from udp import engines, scan_fill
    assert "fill" in engines.ENGINES and engines.ENGINES["fill"].mb == 93
    monkeypatch.setattr(scan_fill.paths, "data_dir", lambda: tmp_path)
    assert not scan_fill.have_model() and engines.status("fill").present is False
    bad = tmp_path / "x.onnx"
    bad.write_bytes(b"not the model")
    assert scan_fill.install_from(str(bad)) is False and not scan_fill.have_model()


def test_lama_is_fed_like_opencv_zoo_and_only_the_area_comes_back(monkeypatch):
    from udp import scan_fill as sf
    seen = {}

    class FakeIn:
        def __init__(self, n):
            self.name = n

    class Fake:                                                           # a model that paints the hole mid-grey
        def get_inputs(self):
            return [FakeIn("image"), FakeIn("mask")]

        def run(self, _out, feed):
            img, m = feed["image"], feed["mask"]
            seen.update(img=img.shape, mask=m.shape, top=float(img.max()), vals=set(np.unique(m)))
            return [img * 255 * (1 - m) + 128 * m]
    monkeypatch.setattr(sf, "_model", lambda: Fake())
    a = _paper(stain=False)
    out = sf.fill(a, (100, 100, 200, 150), use_model=True)
    assert seen["img"] == (1, 3, 512, 512) and seen["mask"] == (1, 1, 512, 512) and seen["top"] <= 1.0
    assert seen["vals"] <= {0.0, 1.0}
    assert abs(out[110:140, 110:190].astype(float).mean() - 128) < 6     # the area from the model
    assert (out[:95] == a[:95]).all()                                     # the rest untouched


# ------------------------------------------------------------------ typed-looking text, the scan's font
@pytest.fixture()
def scan(tmp_path):
    from tests.test_phase28 import make_scan, read
    from udp import ocr
    if not ocr.installed_languages():
        pytest.skip("Tesseract's English isn't installed here")
    path = make_scan(tmp_path / "s.pdf", blur=0.8)
    doc = fitz.open(path)
    read(doc, 0, tmp=tmp_path)
    return doc


def test_typed_words_are_drawn_into_the_scan_and_still_found(scan):
    from udp import pdf_edit as pe
    from udp import scan_edit
    b = next(x for x in pe.text_blocks(scan, 0) if "candidate" in x.text)
    pics_before = len(scan[0].get_images())
    pe.replace_text(scan, b, b.text.replace("Rs 100", "Rs 250"))
    assert scan_edit.last_route == "in place" and len(scan[0].get_images()) == pics_before
    assert scan[0].search_for("250")                                    # (an invisible copy for search)
    trace = [sp for sp in scan[0].get_texttrace() if "".join(chr(c[0]) for c in sp["chars"]).strip() == "250"]
    assert trace and all(sp["type"] == 3 for sp in trace)               # (render mode 3: invisible – the picture
    #                                                                       shows the word)


def _font_scan(path, fontfile):
    src = fitz.open()
    p = src.new_page(width=596, height=842)
    p.insert_font(fontname="F", fontfile=fontfile)
    for i, t in enumerate(["The respondent shall appear before the court on Monday",
                           "and file an affidavit stating the material facts clearly",
                           "The petitioner may reply within two weeks of service",
                           "List the matter after four weeks for the final hearing"]):
        p.insert_text((72, 120 + i * 24), t, fontname="F", fontsize=12)
    data = p.get_pixmap(dpi=200).tobytes("jpg", jpg_quality=85)
    scan = fitz.open()
    sp = scan.new_page(width=596, height=842)
    sp.insert_image(sp.rect, stream=data)
    scan.save(str(path))
    return str(path)


@pytest.mark.parametrize("font, family", [("crosextra/Carlito-Regular.ttf", "Carlito"),
                                          ("crosextra/Caladea-Regular.ttf", "Caladea"),
                                          ("dejavu/DejaVuSans.ttf", "DejaVu Sans")])
def test_the_scans_font_is_named(tmp_path, font, family):
    from udp import ocr, scan_edit
    f = "/usr/share/fonts/truetype/" + font
    if not os.path.exists(f) or not ocr.installed_languages():
        pytest.skip("the font or Tesseract's English isn't on this PC")
    res = scan_edit.recognise(_font_scan(tmp_path / "f.pdf", f), 0)
    assert {ln["font"] for ln in res["lines"]} == {family}


# ------------------------------------------------------------------ Copy / Paste look
def test_copy_and_paste_look_keys(qapp_85, settings, monkeypatch, tmp_path):  # noqa: F811
    from udp import app_keys, config
    from udp import pdf_edit as pe
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((72, 100), "Heading in bold", fontsize=18, fontname="hebo", color=(0.6, 0, 0))
    p.insert_text((72, 160), "plain body text", fontsize=11, fontname="helv")
    path = str(tmp_path / "l.pdf")
    doc.save(path)
    pg = PdfToolsPage(settings)
    pg.resize(1366, 768)
    pg.show()
    ed = pg.show_tool("edit")
    ed.open_path(path)
    qapp_85.processEvents()
    head = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("Heading"))
    body = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("plain"))
    ed._select(head, apply=False)
    ed.copy_look()
    assert "Look copied" in ed.result.msg.text()
    ed._select(body, apply=False)
    ed.paste_look()
    new = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("plain"))
    assert abs(new.size - 18) < 0.3 and new.bold and new.color.lower() == head.color.lower()
    assert abs(new.rect[0] - body.rect[0]) < 0.6                         # its place stays
    assert app_keys.DEFAULTS["pdf.copy_look"] == ["Ctrl+Shift+C"]
    assert app_keys.DEFAULTS["pdf.paste_look"] == ["Ctrl+Shift+V"]
    pg.close()


# ------------------------------------------------------------------ the Grabber through the browser
def test_a_page_is_read_through_the_linked_browser():
    from udp.browser_link import BrowserLinks
    app_end, browser_end = Pipe()
    bl = BrowserLinks()
    bl.attach(app_end, {"browser": "Chrome"})
    asked = []

    def browser():                                                       # the host + extension, in short
        req = json.loads(browser_end.recv_bytes().decode())
        asked.append(req)
        time.sleep(0.2)
        browser_end.send_bytes(json.dumps({"id": req["id"], "links": ["https://example.org/a.pdf", 5],
                                           "url": "https://example.org/page", "title": "Page",
                                           "cookies": "s=1"}).encode())
    t = threading.Thread(target=browser)
    t.start()
    res = bl.read_page("https://example.org/page", timeout=5)
    t.join()
    assert asked[0]["cmd"] == "page" and asked[0]["url"] == "https://example.org/page"
    assert res == {"links": ["https://example.org/a.pdf"], "url": "https://example.org/page", "title": "Page",
                   "cookies": "s=1"}
    assert bl.read_page("file:///c:/x") is None


def test_the_grabber_offers_the_browser_only_when_one_is_linked(qapp_85, settings, tmp_path):  # noqa: F811
    from udp.db import Database
    from udp.gui.grabber_tab import GrabberTab
    from udp.manager import DownloadManager

    class Link:
        def __init__(self, names):
            self.names = names

        def browsers(self):
            return self.names

        def read_page(self, url):
            return {"links": ["https://example.org/report.pdf", "https://example.org/b.zip"], "url": url,
                    "title": "", "cookies": ""}
    m = DownloadManager(settings, Database(tmp_path / "g.db"), autostart_loop=False)
    g = GrabberTab(m, settings)
    g.show()
    qapp_85.processEvents()
    assert not g.browser_btn.isVisible()
    g.browser_link = Link(["Edge"])
    g._sync_browser_btn()
    assert g.browser_btn.isVisible() and g.browser_btn.text() == "Through Edge"
    g.input.setPlainText("https://example.org/page")
    g.grab_via_browser()
    end = time.time() + 10
    while time.time() < end and len(g.links) < 2:
        qapp_85.processEvents()
        time.sleep(0.02)
    assert sorted(lk.url for lk in g.links) == ["https://example.org/b.zip", "https://example.org/report.pdf"]
    g.close()
    m.shutdown()


def test_the_extension_reads_pages_for_the_app():
    root = os.path.join(os.path.dirname(__file__), "..")
    for folder in ("browser_extension", "browser_extension_firefox"):
        js = open(os.path.join(root, folder, "background.js"), encoding="utf-8").read()
        assert 'm.cmd === "page"' in js and "readPageForApp" in js and "ext.tabs.remove(tab.id)" in js
        man = json.load(open(os.path.join(root, folder, "manifest.json"), encoding="utf-8"))
        assert man["version"] == "1.8.0"          # (Phase 142 step 2: "Take exactly this" came in)


def test_the_typing_box_lives_in_its_own_module():
    from udp.gui import pdf_inline, pdf_page
    assert pdf_page.InlineEditor is pdf_inline.InlineEditor
