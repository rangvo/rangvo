"""Phase 32: Find Files previews and sources that answer, Clear list; PDF Tools – Ctrl+wheel zoom, printing,
scanning (WIA), Scan & enhance (looks, cut to the paper, whiteout, PDF)."""
import io
import json
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import finder as fd  # noqa: E402
from tests.conftest import Handler  # noqa: E402


def wait(app, cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


def pdf_bytes(pages=3, landscape_last=False) -> bytes:
    import pymupdf as fitz
    doc = fitz.open()
    for i in range(pages):
        w, h = (842, 595) if landscape_last and i == pages - 1 else (595, 842)
        p = doc.new_page(width=w, height=h)
        p.insert_text((72, 100), f"Page {i + 1}", fontsize=30)
    return doc.tobytes()


@pytest.fixture()
def public_local(monkeypatch):
    real_ok = fd._ip_ok
    monkeypatch.setattr(fd, "_ip_ok", lambda ip: ip.startswith("127.") or real_ok(ip))
    monkeypatch.setattr(fd, "_BAD_HOSTS", __import__("re").compile(r"^$"))


# ================================================================== Find Files
def test_files_are_fetched_like_the_download(server, public_local, settings):
    Handler.static["/p32/paper.pdf"] = (pdf_bytes(2), "application/pdf")
    before = len(Handler.requests)
    f = fd.Found(title="t", url=server + "/p32/paper.pdf", name="paper.pdf", ext=".pdf", source="T")
    assert fd.check(f, settings)[0] == "ok"
    png, what = fd.preview(f, settings)
    assert png and what.startswith("page 1")
    uas = {r["ua"] for r in Handler.requests[before:] if r["path"] == "/p32/paper.pdf"}
    assert uas == {settings.user_agent}                   # the browser-like User-Agent of the download itself
    assert "Rangvo" in fd.user_agent()     # (searches still say who they are – Phase 99: as Rangvo)


def test_a_refusing_address_falls_back_to_the_same_file_elsewhere(server, public_local, settings):
    Handler.static["/p32/copy.pdf"] = (pdf_bytes(2), "application/pdf")
    f = fd.Found(title="t", url=server + "/status/403", name="paper.pdf", ext=".pdf", source="T",
                 alt=[server + "/p32/copy.pdf"])
    verdict, _msg, _size, final = fd.check(f, settings)
    assert verdict == "ok" and final.endswith("/p32/copy.pdf")          # the download uses the copy that works
    png, what = fd.preview(f, settings)
    assert png and what.startswith("page 1")
    alone = fd.Found(title="t", url=server + "/status/403", name="p.pdf", ext=".pdf", source="T")
    png, why = fd.preview(alone, settings)
    assert png is None and "doesn't let apps fetch this file" in why and "Open page" in why
    assert "doesn't let apps fetch" in fd.check(alone, settings)[1]
    assert "doesn't have this file" in fd.refused_why(404, "https://x.example.org/a.pdf")


def test_contact_goes_only_to_wikimedia(settings):
    settings.finder_contact = "me@example.org"
    assert "me@example.org" in fd.Net(settings, contact=True).client.headers["User-Agent"]
    assert "me@example.org" not in fd.Net(settings).client.headers["User-Agent"]
    assert fd.Net(settings, as_file=True).client.headers["User-Agent"] == settings.user_agent


def test_busy_service_is_asked_again(monkeypatch, settings):
    calls = []

    def fake(self, url, params, limit, timeout):
        calls.append(url)
        if len(calls) < 3:
            raise fd._Busy(0.05)
        return json.dumps({"data": [{"title": "Reoperation in cardiac surgery", "year": 2020, "authors": [],
                                     "openAccessPdf": {"url": "https://a.example.org/p.pdf"}, "url": ""}]}).encode(), \
            "application/json", url
    monkeypatch.setattr(fd.Net, "_fetch", fake)
    res = fd.search("reoperation cardiac surgery", "any", ["semanticscholar"], settings)
    assert len(calls) == 3 and res.files and not res.problems
    calls.clear()
    monkeypatch.setattr(fd.Net, "_fetch", lambda self, *a: (_ for _ in ()).throw(fd._Busy(0.01)))
    res = fd.search("reoperation cardiac surgery", "any", ["semanticscholar"], settings)
    assert "busy" in res.busy["Semantic Scholar"] and not res.problems       # (Phase 33: busy isn't a fault)


GUTENBERG_OPDS = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opds="http://opds-spec.org/2010/catalog">
<id>http://www.gutenberg.org/ebooks/search.opds/?query=gitanjali</id><title>Books: gitanjali</title>
<entry><id>http://www.gutenberg.org/ebooks/search.opds/?sort_order=title</id><title>Sort Alphabetically</title>
<link type="application/atom+xml;profile=opds-catalog" rel="http://opds-spec.org/sort/new" href="/ebooks/search.opds/?x=1"/></entry>
<entry><id>http://www.gutenberg.org/ebooks/7164.opds</id><title>Gitanjali</title>
<content type="text">Rabindranath Tagore</content>
<link type="application/atom+xml;profile=opds-catalog" rel="subsection" href="/ebooks/7164.opds"/></entry>
</feed>"""


def test_gutenberg_falls_back_to_its_own_catalogue(monkeypatch, settings):
    import httpx

    def fake(self, url, params=None, limit=fd.MAX_BYTES):
        if "gutendex" in url:
            raise httpx.ReadTimeout("slow")
        assert "gutenberg.org/ebooks/search.opds" in url
        return GUTENBERG_OPDS, "application/atom+xml", url
    monkeypatch.setattr(fd.Net, "fetch", fake)
    res = fd.search("gitanjali", "ebooks", ["gutenberg"], settings)
    assert [f.url for f in res.files] == ["https://www.gutenberg.org/ebooks/7164.epub3.images"]
    f = res.files[0]
    assert f.author == "Rabindranath Tagore" and f.thumb.endswith("pg7164.cover.medium.jpg") and not res.problems


def test_oapen_refusing_apps_uses_openalex_books(monkeypatch, settings):
    seen = []

    def fake(self, url, params=None, limit=fd.MAX_BYTES):
        seen.append((url, dict(params or {})))
        if "oapen" in url:
            raise RuntimeError("answered 403 (refused)")
        return json.dumps({"results": [{"id": "W1", "display_name": "Cardiac surgery: a handbook",
                                        "best_oa_location": {"pdf_url": "https://library.oapen.org/b.pdf"},
                                        "locations": [{"pdf_url": "https://library.oapen.org/b.pdf", "is_oa": True},
                                                      {"pdf_url": "https://repo.example.org/b.pdf", "is_oa": True}],
                                        "authorships": []}]}).encode(), "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fake)
    res = fd.search("cardiac surgery handbook", "ebooks", ["oapen"], settings)
    assert not res.problems and res.files[0].source == "OpenAlex (books)" and "OAPEN refuses" in res.files[0].note
    assert "type:book" in seen[-1][1]["filter"]
    assert res.files[0].alt == ["https://repo.example.org/b.pdf"]            # other copies kept for later


def test_europe_pmc_offers_its_own_copy(monkeypatch, settings):
    def fake(self, url, params=None, limit=fd.MAX_BYTES):
        return json.dumps({"resultList": {"result": [{"title": "Reoperation after cardiac surgery", "pmcid": "PMC123",
                                                      "fullTextUrlList": {"fullTextUrl": [
                                                          {"url": "https://publisher.example.org/a.pdf",
                                                           "documentStyle": "pdf", "availabilityCode": "OA"}]}}]}}
                          ).encode(), "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fake)
    f = fd.search("reoperation cardiac surgery", "any", ["europepmc"], settings).files[0]
    assert f.url == "https://publisher.example.org/a.pdf" and f.alt == ["https://europepmc.org/articles/PMC123?pdf=render"]


def test_only_a_real_searxng_server_is_added(monkeypatch, settings):
    def fake(self, url, params=None, limit=fd.MAX_BYTES):
        if "annas" in url:
            raise RuntimeError("answered 403 (refused)")
        if "notsearx" in url:
            return b"<html>hello</html>", "text/html", url
        return json.dumps({"results": []}).encode(), "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fake)
    ok, why = fd.test_searxng({"url": "https://annas.example.org", "kind": "searxng"}, settings)
    assert not ok and "isn't a SearXNG server" in why
    assert not fd.test_searxng({"url": "https://notsearx.example.org", "kind": "searxng"}, settings)[0]
    assert fd.test_searxng({"url": "https://searx.example.org", "kind": "searxng"}, settings) == (True, "")


def test_page_clear_list_and_details_actions(app, settings, monkeypatch):
    from udp.gui.finder_page import DetailsDialog, FinderPage
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = False
    ok, _w, src = fd.check_source({"name": "annas-archive.gl", "kind": "searxng", "url": "https://annas-archive.gl"})
    settings.finder_custom = [src]
    settings.finder_sources = ["openalex", "commons", f"my:{src['id']}"]
    page = FinderPage(object(), settings)
    res = fd.SearchResult(files=[fd.Found(title="Reoperation", url="https://e.org/a.pdf", name="a.pdf", ext=".pdf",
                                          source="OpenAlex")], counts={"OpenAlex": 1},
                          problems={"annas-archive.gl": "refused (403) – it isn't a SearXNG server that lets apps "
                                                        "search; switch it off (Details)",
                                    "Wikimedia Commons": "refused (403) – Wikimedia asks apps for a contact: add one "
                                                         "(Details)"},
                          keys={"annas-archive.gl": f"my:{src['id']}", "Wikimedia Commons": "commons",
                                "OpenAlex": "openalex"}, query="reoperation")
    page.res = res
    page._fill()
    assert page.table.rowCount() == 1 and page.clear_b.isEnabled()
    dlg = DetailsDialog(page, res)
    assert hasattr(dlg, "contact")                                   # Wikimedia: a contact can be added right there
    dlg._switch_off()
    assert settings.finder_sources == ["openalex"]                   # both refusing sources switched off
    assert "Switched off" in page.status.text()
    page.clear()
    assert page.table.rowCount() == 0 and page.res is None and page.panel.f is None and not page.clear_b.isEnabled()
    page.close()


# ================================================================== zoom and printing
def test_ctrl_wheel_zooms_the_pdf_view(app):
    import pymupdf as fitz
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication
    from udp.gui.pdf_page import PdfView
    doc = fitz.open("pdf", pdf_bytes(3))
    v = PdfView()
    v.resize(800, 600)
    v.show()
    v.set_doc(doc)
    app.processEvents()
    fit = v.zoom_factor()
    ev = QWheelEvent(QPointF(200, 200), QPointF(200, 200), QPoint(0, 0), QPoint(0, 240), Qt.NoButton,
                     Qt.ControlModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(v.area.viewport(), ev)
    assert wait(app, lambda: abs(v.zoom_factor() - fit * 1.21) < 0.01, 3)       # 2 notches = +21 %
    assert v.zoom.currentText() == f"{round(fit * 1.21 * 100)}%"
    assert v.canvas.width() > 600
    v.step_zoom(-1)
    assert abs(v.zoom_factor() - fit) < 0.01
    v.set_zoom(0)
    assert v.zoom.currentText() == "Fit width"
    plain = QWheelEvent(QPointF(200, 200), QPointF(200, 200), QPoint(0, 0), QPoint(0, -120), Qt.NoButton,
                        Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(v.area.viewport(), plain)                             # without Ctrl: just scrolls
    assert wait(app, lambda: True, 0.2) and v.zoom.currentText() == "Fit width"
    v.close()


def test_reader_zooms_with_ctrl_wheel(app, settings, tmp_path):
    from udp.gui.library_page import ReaderView
    from udp.library import Library
    p = tmp_path / "book.pdf"
    p.write_bytes(pdf_bytes(4))
    lib = Library(tmp_path / "lib.db")
    r = ReaderView(lib, settings)
    r.resize(900, 700)
    r.show()
    assert r.open_book(lib.add(str(p)))
    app.processEvents()
    z = r.zoom
    r._wheel_zoom(z * 1.5, __import__("PySide6.QtCore", fromlist=["QPointF"]).QPointF(100, 100))
    assert r.fit == "manual" and abs(r.zoom - z * 1.5) < 1e-3 and r.fit_box.currentText() == f"{round(z * 150)}%"
    r.close()


def test_printing_pages_ranges_rotation_and_black_and_white(app, tmp_path):
    import pymupdf as fitz
    from PySide6.QtPrintSupport import QPrinter
    from udp.gui import printing
    doc = fitz.open("pdf", pdf_bytes(5, landscape_last=True))
    pr = QPrinter(QPrinter.HighResolution)
    out = tmp_path / "printed.pdf"
    pr.setOutputFileName(str(out))
    pr.setPrintRange(QPrinter.PageRange)
    pr.setFromTo(4, 5)
    pages = printing.pages_to_print(pr, doc.page_count, 0)
    assert pages == [3, 4]
    assert printing.render(pr, doc, pages, "fit", "gray") == 2
    o = fitz.open(str(out))
    assert o.page_count == 2 and o[1].rect.width < o[1].rect.height              # the landscape page turned to fit
    pix = o[1].get_pixmap(dpi=30)
    assert len(set(pix.samples[i:i + 3] for i in range(0, len(pix.samples), 3)
                   if pix.samples[i] != pix.samples[i + 1] or pix.samples[i] != pix.samples[i + 2])) == 0  # gray
    pr.setPrintRange(QPrinter.CurrentPage)
    assert printing.pages_to_print(pr, 5, 2) == [2]
    assert printing.parse_ranges("1-3, 7, 10-", 12) == [0, 1, 2, 6, 9, 10, 11] and printing.parse_ranges("x", 3) == []


def test_printing_respects_no_print_permission(app, tmp_path, monkeypatch):
    import pymupdf as fitz
    from udp.gui import printing
    d = fitz.open("pdf", pdf_bytes(1))
    locked = tmp_path / "locked.pdf"
    d.save(str(locked), encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="",
           permissions=fitz.PDF_PERM_ACCESSIBILITY)
    doc = fitz.open(str(locked))
    assert not printing.can_print(doc)
    said = []
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.warning", lambda *a, **k: said.append(a[2]))
    assert printing.print_document(None, doc) == 0 and "doesn't allow printing" in said[0]


def test_print_preview_has_scaling_and_colour(app):
    import pymupdf as fitz
    from PySide6.QtPrintSupport import QPrinter
    from udp.gui import printing
    doc = fitz.open("pdf", pdf_bytes(2))
    state = {"scaling": "fit", "colour": "colour", "printed": 0}
    calls = []
    pv = printing.make_preview(None, QPrinter(QPrinter.HighResolution), "t", state,
                               lambda p: calls.append(printing.render(p, doc, [0, 1], state["scaling"],
                                                                      state["colour"], dpi=40)))
    pv.preview_widget.updatePreview()
    pv.scaling_box.setCurrentIndex(1)
    pv.colour_box.setCurrentIndex(1)
    assert {k: state[k] for k in ("scaling", "colour", "printed")} == {"scaling": "actual", "colour": "gray",
                                                                        "printed": 0} and calls and calls[-1] == 2
    # (Phase 60 adds the page choice to the same state)
    pv.close()


def test_ctrl_p_in_pdf_tools_prints_the_open_file(app, settings, tmp_path, monkeypatch):
    from udp.gui import printing
    from udp.gui.pdf_page import PdfToolsPage
    p = tmp_path / "a.pdf"
    p.write_bytes(pdf_bytes(2))
    page = PdfToolsPage(settings)
    page.open_path(str(p), "edit")
    got = []
    monkeypatch.setattr(printing, "print_document", lambda parent, doc, cur=0, title="": got.append((doc.page_count,
                                                                                                   title)) or 1)
    page.print_current()
    assert got == [(2, "a.pdf")]
    page.close()


# ================================================================== scanning and enhancing
def _photo(path, angle=0.0):
    """A photo of a page of text lying on a desk, at an angle, with a shadow."""
    import cv2
    import numpy as np
    page = np.full((1400, 1000, 3), 235, np.uint8)
    for i in range(28):
        cv2.putText(page, f"Line {i + 1}: the quick brown fox jumps over the lazy dog", (60, 90 + i * 44),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.85, (40, 40, 40), 2)
    if angle:
        m = cv2.getRotationMatrix2D((500, 700), angle, 1.0)
        page = cv2.warpAffine(page, m, (1000, 1400), borderValue=(235, 235, 235))
    desk = np.full((1800, 1500, 3), (60, 80, 100), np.uint8)
    src = np.float32([[0, 0], [999, 0], [999, 1399], [0, 1399]])
    dst = np.float32([[200, 180], [1260, 260], [1330, 1650], [150, 1560]])
    photo = cv2.warpPerspective(page, cv2.getPerspectiveTransform(src, dst), (1500, 1800), dst=desk.copy(),
                                borderMode=cv2.BORDER_TRANSPARENT)
    grad = np.tile(np.linspace(0.55, 1.0, 1500, dtype=np.float32), (1800, 1))[..., None]
    cv2.imwrite(str(path), (photo.astype(np.float32) * grad).astype(np.uint8))
    return str(path)


def test_paper_is_found_and_every_look_works(tmp_path):
    import numpy as np
    from udp import docscan as ds
    src = _photo(tmp_path / "photo.jpg")
    q = ds.find_paper(ds.original(src))
    want = [[200 / 1500, 180 / 1800], [1260 / 1500, 260 / 1800], [1330 / 1500, 1650 / 1800], [150 / 1500, 1560 / 1800]]
    assert q and all(abs(a - b) < 0.02 for p, w in zip(q, want) for a, b in zip(p, w))
    page = ds.Page(src=src, quad=q)
    for key in ds.PRESET_KEYS:
        page.preset = key
        img = ds.render(page, 800)
        assert img.ndim == 3 and max(img.shape[:2]) <= 800
        if key in ("auto", "whiten", "bw", "ocr"):
            corner = img[: img.shape[0] // 10, -img.shape[1] // 10:]
            assert corner.mean() > 235, key                       # the paper (in the shadow, too) is white
        if key in ("bw", "ocr"):                 # (Phase 34: the screen copy is made smaller AFTER black & white,
            full = ds.render(page)              # so it has grey edges; the page itself is pure black & white)
            assert set(np.unique(full)) <= {0, 255}, key
    assert ds.find_paper(np.full((500, 400, 3), 255, np.uint8)) is None    # no paper edge: the whole picture


def test_straightening_and_whiteout(tmp_path):
    import cv2
    from udp import docscan as ds
    src = _photo(tmp_path / "tilted.jpg", angle=4)
    flat = ds.warp(ds.original(src), ds.find_paper(ds.original(src)))
    assert 2.5 < abs(ds.skew_angle(cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY))) < 5.5
    assert abs(ds.skew_angle(cv2.cvtColor(ds.deskew(flat), cv2.COLOR_BGR2GRAY))) < 1.0
    page = ds.Page(src=src, preset="bw", strokes=[{"pts": [[0.0, 0.0], [1.0, 1.0]], "r": 0.05}])
    img = ds.render(page, 600)
    h, w = img.shape[:2]
    assert img[h // 2, w // 2].min() == 255                       # painted white along the diagonal
    assert ds.rotate90(img, 1).shape[:2] == (w, h)


def test_scan_pages_become_one_small_pdf(tmp_path):
    import pymupdf as fitz
    from udp import docscan as ds
    src = _photo(tmp_path / "p.jpg")
    q = ds.find_paper(ds.original(src))
    pages = [ds.Page(src=src, quad=q, preset="bw"), ds.Page(src=src, quad=q, preset="vivid", rot=1)]
    out = ds.save_pdf(pages, str(tmp_path / "scan.pdf"), "a4", 80)
    d = fitz.open(out)
    assert d.page_count == 2 and d[0].rect.width == 595 and d[1].rect.width > d[1].rect.height
    assert len(d[0].get_images()) == 1
    bw_size = len(d.extract_image(d[0].get_images()[0][0])["image"])
    assert bw_size < 250_000             # a 1-bit page of text is small (Phase 34: made at twice the resolution)
    assert not os.path.exists(out + ".part")


def test_scanner_answers_are_understood(monkeypatch, tmp_path):
    from udp import scanner
    out = tmp_path / "scans"
    out.mkdir()
    good = out / "scan_1.png"
    good.write_bytes(b"x")
    monkeypatch.setattr(scanner, "available", lambda: True)
    asked = []

    def run(args, timeout=0):
        asked.append(args)
        return f"PAGE\t{good}\nPAGE\t{tmp_path / 'elsewhere.png'}\n"
    monkeypatch.setattr(scanner, "_run_script", run)
    assert scanner.scan(str(out), "feeder", 300, "gray") == [str(good)]          # only pictures in our folder
    assert asked[0][asked[0].index("-Intent") + 1] == "2" and asked[0][asked[0].index("-Mode") + 1] == "feeder"
    monkeypatch.setattr(scanner, "_run_script", lambda a, timeout=0: "CANCELLED\n")
    assert scanner.scan(str(out)) == []
    monkeypatch.setattr(scanner, "_run_script", lambda a, timeout=0: "ERROR\t80210015\tno device\n")
    with pytest.raises(scanner.ScanError, match="No scanner was found"):
        scanner.scan(str(out))
    monkeypatch.setattr(scanner, "_run_script", lambda a, timeout=0: "DEVICE\t{6BDD1FC6}\\0000\tHP LaserJet MFP\n")
    assert scanner.scanners() == [("{6BDD1FC6}\\0000", "HP LaserJet MFP")]
    with pytest.raises(ValueError):
        scanner.scan(str(out), mode="; Remove-Item C:\\")                         # only the two known modes
    assert "$env:UDP_SCAN_OUTDIR" in scanner.SCRIPT and str(out) not in scanner.SCRIPT


def test_scan_script_gets_its_values_outside_its_text(monkeypatch, tmp_path):
    import subprocess
    from udp import scanner, wincom
    monkeypatch.setattr(wincom, "available", lambda: False)      # (Phase 96: COM is used first; this is the fallback)
    seen = {}

    class R:                                     # (Phase 95: Popen – a slow scan is never cut off half-way)
        def __init__(self, cmd, **kw):
            seen["cmd"], seen["env"] = cmd, kw["env"]

        def communicate(self, input=None, timeout=None):     # (Phase 95.1: the script comes through the input)
            seen["input"] = input
            return b"CANCELLED\n", b""
    monkeypatch.setattr(subprocess, "Popen", R)
    odd = str(tmp_path / "it's; $(Remove-Item x)")
    scanner._run_script(["-Mode", "feeder", "-OutDir", odd, "-Dpi", "300"])
    script = seen["input"]
    assert script == scanner.script_input() and odd.encode() not in script     # the text never changes
    assert "-EncodedCommand" not in seen["cmd"]
    assert seen["env"]["UDP_SCAN_OUTDIR"] == odd and seen["env"]["UDP_SCAN_MODE"] == "feeder"
    assert "-File" not in seen["cmd"] and "Bypass" not in seen["cmd"]


def test_scan_tool_end_to_end(app, settings, tmp_path, monkeypatch):
    import pymupdf as fitz
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    t = page.show_tool("scan")
    a, b = _photo(tmp_path / "a.jpg"), _photo(tmp_path / "b.jpg", angle=3)
    t.add_pictures([a, b])
    assert wait(app, lambda: len(t.pages) == 2 and all(p.quad for p in t.pages), 30)   # the paper found on both
    assert t.list.count() == 2 and t.list.item(1).text() == "Page 2"
    t.list.setCurrentRow(0)
    t._set_preset("bw")
    t._preset_all()
    assert [p.preset for p in t.pages] == ["bw", "bw"]
    t._rotate(1)
    assert t.pages[0].rot == 1 and t.pages[0].quad is None
    t._stroke([[0.1, 0.1], [0.5, 0.1]], 0.02)
    t._undo_stroke()
    assert t.pages[0].strokes == []
    assert wait(app, lambda: t.canvas.pix is not None and not t.canvas.pix.isNull(), 20)
    # (Phase 70: the looks are a compact list of names – the pictures of the page in every look were removed at the
    # owner's request, so there is nothing more to wait for here)
    out = tmp_path / "out.pdf"
    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getSaveFileName", lambda *a, **k: (str(out), ""))
    t._save()
    assert wait(app, lambda: out.exists() and "Saved" in t.result.msg.text(), 60), t.result.msg.text()
    assert fitz.open(str(out)).page_count == 2
    t._delete()
    assert len(t.pages) == 1
    page.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a
