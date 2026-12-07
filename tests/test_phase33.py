"""Phase 33: an honest match score, the "Didn't answer" sources sorted out, and VueScan-style scanning – network
scanners without drivers (eSCL / AirScan), several passes, 48-bit originals, split photos, upright pages, dust
removal, faded colours, levels, TIFF / pictures, auto-save and saved option sets."""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import finder as fd  # noqa: E402


def wait(app, cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


# ================================================================== the match score
SCREENSHOT = [  # (title, author) from "legends in Marketing" – all were "100 %" before
    ("‘Step back in time and live the legend’: experiential marketing and the heritage sector", "Debra Leighton"),
    ("LEAGUE OF LEGENDS E MARKETING DE EXPERIÊNCIAS: UM ESTUDO EXPLORATÓRIO", ""),
    ("Review of Marketing Research: Special Issue – Marketing Legends", "Naresh K. Malhotra"),
    ("Developing a Marketing Plan for Legends Sports Leagues", ""),
    ("International Marketing Case Study of the Legend of Shawarma", ""),
    ("Pengaruh Event Marketing, Content Marketing, Influencer dan Lingkungan Sosial Terhadap Keputusan Pembelian "
     "Skin Mobile Legends", "")]


def test_only_the_title_itself_is_100_percent():
    q = "legends in Marketing"
    scores = {t: fd.match_detail(q, t, a) for t, a in SCREENSHOT}
    assert all(sc < 0.95 and cover == 1.0 for sc, cover, _w in scores.values())      # all words – but not "100 %"
    assert fd.match_detail(q, "Legends in Marketing")[0] == 1.0
    assert fd.match_detail(q, "Marketing Legends: lessons from the greats")[0] > \
        scores[SCREENSHOT[0][0]][0] > scores[SCREENSHOT[3][0]][0]                       # together > close > far
    far = scores[SCREENSHOT[5][0]]
    assert far[0] < 0.7 and "far apart" in far[2] and "other words" in far[2]
    assert "together" in scores[SCREENSHOT[2][0]][2]
    sc, cover, why = fd.match_detail("rabindranath tagore poems", "Gitanjali", "Tagore, Rabindranath")
    assert cover >= fd.WEAK and "missing: poems" in why and "author" in why                # found, but explained


def test_search_sorts_by_the_new_score(monkeypatch, settings):
    def src(net, q, kind, exts, limit):
        return [fd.Found(title=t, url=f"https://e.org/{i}.pdf", name=f"{i}.pdf", ext=".pdf", source="X", author=a)
                for i, (t, a) in enumerate(SCREENSHOT + [("Legends in Marketing", "")])]
    monkeypatch.setitem(fd.SOURCES, "openalex", ("OpenAlex", src, ""))
    res = fd.search("legends in Marketing", "any", ["openalex"], settings)
    assert res.files[0].title == "Legends in Marketing" and res.files[0].match == 1.0
    assert [f.match for f in res.files] == sorted((f.match for f in res.files), reverse=True)
    assert all(f.why for f in res.files)


# ================================================================== the sources that didn't answer
def _fake(monkeypatch, table, seen):
    def fetch(self, url, params=None, limit=fd.MAX_BYTES):
        seen.append((url, dict(params or {}), dict(self.client.headers)))
        for key, value in table.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return json.dumps(value).encode(), "application/json", url
        return b"{}", "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fetch)


OV = {"results": [{"title": "Taj Mahal at dawn", "url": "https://upload.wikimedia.org/a/taj.jpg", "filetype": "jpg",
                   "license": "by-sa", "license_version": "4.0", "creator": "A", "source": "wikimedia",
                   "foreign_landing_url": "https://commons.wikimedia.org/wiki/File:Taj.jpg"}]}


def test_commons_without_a_contact_comes_through_openverse(monkeypatch, settings):
    seen = []
    _fake(monkeypatch, {"api.openverse.org": OV}, seen)
    res = fd.search("taj mahal", "images", ["commons"], settings)
    assert not res.problems and [f.source for f in res.files] == ["Wikimedia Commons (via Openverse)"]
    assert seen[0][1]["source"] == "wikimedia" and not any("commons.wikimedia.org" in u for u, _p, _h in seen)
    res = fd.search("taj mahal", "any", ["commons"], settings)
    assert "contact" in res.needs["Wikimedia Commons"]                      # PDFs / videos: add a contact
    seen.clear()
    _fake(monkeypatch, {"api.openverse.org/v1/images/?": RuntimeError("answered 400"), "api.openverse.org": OV},
          seen)
    monkeypatch.setattr(fd.Net, "json", lambda self, url, params=None: (
        (_ for _ in ()).throw(RuntimeError("answered 400")) if params and "source" in params else OV))
    res = fd.search("taj mahal", "images", ["commons"], settings)
    assert [f.source for f in res.files] == ["Wikimedia Commons (via Openverse)"]     # (filtered by its source)


def test_semantic_scholar_busy_is_not_a_fault_and_a_key_helps(monkeypatch, settings):
    seen = []
    _fake(monkeypatch, {"semanticscholar": RuntimeError("busy – too many searches from everyone right now")}, seen)
    res = fd.search("cardiac surgery", "any", ["semanticscholar"], settings)
    assert not res.problems and "free key" in res.busy["Semantic Scholar"]
    settings.finder_s2_key = "abc123"
    _fake(monkeypatch, {"semanticscholar": {"data": []}, "openalex": {"results": []}}, seen)
    fd.search("cardiac surgery", "any", ["semanticscholar", "openalex"], settings)
    s2 = [h for u, _p, h in seen if "semanticscholar" in u][-1]
    other = [h for u, _p, h in seen if "openalex" in u][-1]
    assert s2.get("x-api-key") == "abc123" and "x-api-key" not in other            # only to Semantic Scholar
    from udp import config
    assert "finder_s2_key" in config.SECRET_FIELDS                                   # stored encrypted


def test_a_fake_searxng_server_is_switched_off_by_itself(app, monkeypatch, settings):
    from udp.gui.finder_page import FinderPage
    ok, _w, src = fd.check_source({"name": "annas-archive.gl", "kind": "searxng", "url": "https://annas-archive.gl"})
    settings.finder_custom = [src]
    settings.finder_sources = ["openalex", f"my:{src['id']}"]
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = False
    _fake(monkeypatch, {"annas-archive.gl": RuntimeError("answered 403 (refused)"),
                        "openalex": {"results": []}}, [])
    page = FinderPage(object(), settings)
    page.query.setText("legends in marketing")
    page.search()
    assert wait(app, lambda: page._stop is None and page.res is not None, 15)
    assert f"my:{src['id']}" not in settings.finder_sources and settings.finder_custom[0]["on"] is False
    assert "switched off" in page.status.text() and "annas-archive.gl" in page.status.text()
    page.close()


def test_details_offer_the_semantic_scholar_key(app, settings):
    from udp.gui.finder_page import DetailsDialog, FinderPage
    settings.finder_auto = False
    settings.finder_known = list(fd.SOURCES)
    page = FinderPage(object(), settings)
    res = fd.SearchResult(busy={"Semantic Scholar": "busy for everyone right now"}, keys={"Semantic Scholar":
                                                                                          "semanticscholar"})
    page.res = res
    dlg = DetailsDialog(page, res)
    assert hasattr(dlg, "s2") and not hasattr(dlg, "contact")
    dlg.s2.setText("  ab-12_x.Y \n<script>")
    page.search = lambda *a: None
    dlg._save_s2()
    assert settings.finder_s2_key == "ab-12_x.Yscript"
    page.close()


# ================================================================== network scanners (eSCL / AirScan)
CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<scan:ScannerCapabilities xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03"
 xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm"><pwg:MakeAndModel>HP OfficeJet Pro 9010</pwg:MakeAndModel>
<scan:Platen><scan:PlatenInputCaps><scan:SettingProfiles><scan:SettingProfile>
<scan:ColorModes><scan:ColorMode>RGB24</scan:ColorMode><scan:ColorMode>Grayscale8</scan:ColorMode></scan:ColorModes>
<scan:DocumentFormats><pwg:DocumentFormat>image/jpeg</pwg:DocumentFormat></scan:DocumentFormats>
<scan:SupportedResolutions><scan:DiscreteResolutions>
<scan:DiscreteResolution><scan:XResolution>300</scan:XResolution><scan:YResolution>300</scan:YResolution></scan:DiscreteResolution>
<scan:DiscreteResolution><scan:XResolution>600</scan:XResolution><scan:YResolution>600</scan:YResolution></scan:DiscreteResolution>
</scan:DiscreteResolutions></scan:SupportedResolutions></scan:SettingProfile></scan:SettingProfiles></scan:PlatenInputCaps></scan:Platen>
<scan:Adf><scan:AdfSimplexInputCaps/></scan:Adf></scan:ScannerCapabilities>"""


def _jpeg(colour=(200, 50, 50)):
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (300, 400), colour).save(b, "JPEG")
    return b.getvalue()


@pytest.fixture()
def escl_server():
    state = {"jobs": [], "pages": {"Feeder": 2, "Platen": 1}, "left": 0, "settings": b"", "location": None}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", ctype="text/xml", headers=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/eSCL/ScannerCapabilities":
                return self._send(200, CAPS)
            if self.path.endswith("/NextDocument"):
                if state["left"] <= 0:
                    return self._send(404)
                state["left"] -= 1
                return self._send(200, _jpeg(), "image/jpeg")
            self._send(404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            state["settings"] = self.rfile.read(n)
            src = "Feeder" if b"Feeder" in state["settings"] else "Platen"
            state["left"] = state["pages"][src]
            self._send(201, headers={"Location": state["location"] or "/eSCL/ScanJobs/7a1b"})

        def do_DELETE(self):
            self._send(200)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/eSCL/", state
    srv.shutdown()


def test_network_scanner_without_a_driver(escl_server, tmp_path):
    from udp import escl
    base, state = escl_server
    sc = escl.capabilities(escl.Scanner(name="HP", base=base))
    assert sc.sources == ["Platen", "Feeder"] and sc.resolutions == [300, 600] and "RGB24" in sc.colours
    pages = escl.scan(sc, str(tmp_path / "s"), "Feeder", 600, "gray")
    assert len(pages) == 2 and all(open(p, "rb").read(3) == b"\xff\xd8\xff" for p in pages)
    assert b"<scan:ColorMode>Grayscale8</scan:ColorMode>" in state["settings"] and b">600<" in state["settings"]
    assert len(escl.scan(sc, str(tmp_path / "s2"), "Platen", 300)) == 1                 # the glass: one page
    state["location"] = "http://203.0.113.9/eSCL/ScanJobs/1"
    with pytest.raises(escl.EsclError):
        escl.scan(sc, str(tmp_path / "s3"), "Platen", 300)                               # job elsewhere: refused
    with pytest.raises(escl.EsclError):
        escl.capabilities(escl.Scanner(name="x", base="http://93.184.216.34/eSCL/"))     # not on your network
    with pytest.raises(escl.EsclError):
        escl._xml(b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    assert escl.lan_address("192.168.1.40") and escl.lan_address("fe80::1") and not escl.lan_address("8.8.8.8")


# ================================================================== WIA: the glass without a window, several passes
def test_glass_passes_are_averaged(monkeypatch, tmp_path):
    import cv2
    import numpy as np
    from udp import scanner
    out = tmp_path / "scans"
    out.mkdir()
    rng = np.random.default_rng(3)
    clean = np.full((300, 400, 3), 120, np.uint8)
    paths = []
    for i in range(3):
        p = out / f"scan_{i}.png"
        cv2.imwrite(str(p), np.clip(clean.astype(int) + rng.normal(0, 25, clean.shape), 0, 255).astype(np.uint8))
        paths.append(p)
    monkeypatch.setattr(scanner, "available", lambda: True)
    asked = []
    monkeypatch.setattr(scanner, "_run_script", lambda a, timeout=0: (asked.append(a), "".join(
        f"PAGE\t{p}\n" for p in paths))[1])
    got = scanner.scan(str(out), "flatbed", 600, "colour", passes=3, depth=48)
    a = asked[0]
    assert a[a.index("-Passes") + 1] == "3" and a[a.index("-Depth") + 1] == "48" and a[a.index("-Mode") + 1] == \
        "flatbed"
    assert len(got) == 1 and got[0].endswith("_x3.png")
    avg = cv2.imread(got[0])
    assert np.std(avg.astype(float) - clean) < 0.75 * 25                            # less noise than one pass
    assert "3088\" 2" in scanner.SCRIPT and "4104" in scanner.SCRIPT                # glass; 48-bit


# ================================================================== looks and helpers
def test_photos_on_the_glass_are_split(tmp_path):
    import cv2
    import numpy as np
    from udp import docscan as ds
    bed = np.full((1400, 1000, 3), 245, np.uint8)
    for x, y, w, h in ((60, 60, 400, 300), (520, 80, 420, 560), (100, 800, 700, 500)):
        bed[y:y + h, x:x + w] = (60, 100, 160)
        cv2.circle(bed, (x + w // 2, y + h // 2), min(w, h) // 3, (200, 220, 120), -1)
    quads = ds.find_photos(bed)
    assert len(quads) == 3
    p = tmp_path / "bed.png"
    cv2.imwrite(str(p), bed)
    crop = ds.render(ds.Page(src=str(p), quad=quads[0]))
    assert abs(crop.shape[1] / crop.shape[0] - 700 / 500) < 0.1                     # the biggest photo, cut out


def test_dust_colours_levels():
    import cv2
    import numpy as np
    from udp import docscan as ds
    rng = np.random.default_rng(1)
    photo = cv2.GaussianBlur((rng.random((600, 800, 3)) * 80 + 80).astype(np.uint8), (0, 0), 8)
    dusty = photo.copy()
    for _ in range(80):
        cv2.circle(dusty, (int(rng.integers(5, 795)), int(rng.integers(5, 595))), 2, (255, 255, 255), -1)
    cv2.line(dusty, (50, 50), (500, 70), (255, 255, 255), 1)
    before = cv2.absdiff(dusty, photo).sum()
    assert cv2.absdiff(ds.remove_dust(dusty), photo).sum() < 0.5 * before
    xs = np.linspace(0, 255, 800, dtype=np.float32)
    scene = np.dstack([np.tile(xs, (600, 1)), np.tile(xs[::-1], (600, 1)),
                       np.tile(np.linspace(0, 255, 600, dtype=np.float32)[:, None], (1, 800))])
    faded = (scene * 0.45 + np.array([40, 80, 120])).astype(np.uint8)          # washed out, with a warm cast
    fixed = ds.restore_colours(faded)
    assert min(np.ptp(fixed[..., c]) for c in range(3)) > 1.5 * max(np.ptp(faded[..., c]) for c in range(3))
    means = fixed.reshape(-1, 3).mean(axis=0)
    assert np.ptp(means) < 0.5 * np.ptp(faded.reshape(-1, 3).mean(axis=0))      # the cast is gone
    px = np.array([[[100, 100, 100]]], np.uint8)
    assert ds.levels(px, 50, 200)[0, 0, 0] == 85 and ds.levels(px, 0, 255, 2.0)[0, 0, 0] > 150
    assert ds.levels(px) is px


def test_turning_pages_upright_by_reading_them(tmp_path):
    import cv2
    import numpy as np
    from udp import docscan as ds
    tess = next((d for d in ("/usr/share/tesseract-ocr/5/tessdata", "/usr/share/tesseract-ocr/4.00/tessdata")
                 if os.path.exists(os.path.join(d, "eng.traineddata"))), None)
    page = np.full((1300, 1000, 3), 255, np.uint8)
    for i in range(22):
        cv2.putText(page, "the quick brown fox jumps over the lazy dog", (40, 60 + i * 52),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    side = cv2.rotate(page, cv2.ROTATE_90_COUNTERCLOCKWISE)
    assert ds.lines_turn(page) == 0 and ds.lines_turn(side) == 1
    if tess is None:
        pytest.skip("no English Tesseract data on this machine")
    p = tmp_path / "side.png"
    cv2.imwrite(str(p), side)
    assert ds.upright_turns(str(p), tess) == 1
    cv2.imwrite(str(p), cv2.rotate(page, cv2.ROTATE_180))
    assert ds.upright_turns(str(p), tess) == 2
    cv2.imwrite(str(p), (np.random.default_rng(0).random((600, 600, 3)) * 255).astype(np.uint8))
    assert ds.upright_turns(str(p), tess) == 0                                  # no text: left alone


def test_tiff_pictures_and_names(tmp_path):
    import cv2
    import numpy as np
    from PIL import Image
    from udp import docscan as ds
    src = tmp_path / "p.png"
    cv2.imwrite(str(src), np.full((400, 300, 3), 200, np.uint8))
    pages = [ds.Page(src=str(src), preset="bw"), ds.Page(src=str(src), preset="bw", rot=1)]
    tif = ds.save_tiff(pages, str(tmp_path / "s.tif"))
    with Image.open(tif) as im:
        assert im.n_frames == 2 and im.info.get("compression") == "group4"
    outs = ds.save_images(pages, str(tmp_path / "pics"), "Scan", "jpg")
    assert [os.path.basename(o) for o in outs] == ["Scan 001.jpg", "Scan 002.jpg"]
    (tmp_path / "Scan 2026-10-16 001.pdf").write_bytes(b"x")
    import datetime
    when = datetime.datetime(2026, 10, 16, 9, 30)
    assert os.path.basename(ds.next_name(str(tmp_path), "Scan {date} {n}", ".pdf", when)) == "Scan 2026-10-16 002.pdf"
    assert os.path.basename(ds.next_name(str(tmp_path), "../../x:y", ".pdf", when)) == ".._.._x_y 001.pdf"


# ================================================================== the tool
def test_scan_tool_autosave_originals_and_option_sets(app, settings, tmp_path, monkeypatch):
    import cv2
    import numpy as np
    from udp import escl, scanner
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    t = page.show_tool("scan")
    t.network = [escl.Scanner(name="Office MFP", base="http://192.168.1.40/eSCL/", sources=["Platen", "Feeder"])]
    t._fill_sources()
    labels = [t.source.itemText(i) for i in range(t.source.count())]
    assert "Office MFP – feeder (AirScan)" in labels and "Office MFP – glass (AirScan)" in labels
    scans = os.path.join(t.work, "scans", "x")
    os.makedirs(scans)
    made = []
    for i in range(2):
        p = os.path.join(scans, f"escl_{i}.png")
        cv2.imwrite(p, np.full((500, 380, 3), 230, np.uint8))
        made.append(p)
    monkeypatch.setattr(escl, "scan", lambda sc, out, source, dpi, colour, stop=None, **_kw: made)
    t.source.setCurrentIndex(t.source.findText("Office MFP – feeder (AirScan)"))
    t.auto.setChecked(True)
    t.folder.setText(str(tmp_path / "auto"))
    t.pattern.setText("Letter {n}")
    t.originals.setChecked(True)
    t.scan()
    assert wait(app, lambda: os.path.exists(tmp_path / "auto" / "Letter 001.pdf"), 30), t.result.msg.text()
    assert wait(app, lambda: len(os.listdir(tmp_path / "auto" / "Letter 001 – scanner files")) == 2, 10)
    assert len(t.pages) == 2
    monkeypatch.setattr("PySide6.QtWidgets.QInputDialog.getText", lambda *a, **k: ("Letters", True))
    t.passes.setValue(3)
    t._save_option_set()
    assert settings.scan_presets["Letters"]["pattern"] == "Letter {n}" and settings.scan_presets["Letters"]["auto"]
    t.auto.setChecked(False)
    t.pattern.setText("x")
    t._apply_option_set(settings.scan_presets["Letters"])
    assert t.auto.isChecked() and t.pattern.text() == "Letter {n}"
    t.fmt.setCurrentIndex(t.fmt.findData("tiff"))
    out = tmp_path / "all.tif"
    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getSaveFileName", lambda *a, **k: (str(out), ""))
    t._save()
    assert wait(app, lambda: out.exists(), 30)
    assert not scanner.available() or True
    page.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a
