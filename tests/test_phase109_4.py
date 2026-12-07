"""Phase 109.4 (6 Dec 2026): what the owner's test run of 17:35 showed – Bold of Arial / Times never found, a torrent
that ends FAILED, a second server on a busy port, the tests' tray icon and private channel, and Copy / Paste look."""
import os
import sys
import threading

import pymupdf as fitz
import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)


# ------------------------------------------------------------------ fonts named in many languages
def _font(path, family, sub, ps, bold):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((500, 0))
    pen.lineTo((250, 700))
    pen.closePath()
    g = pen.glyph()
    fb.setupGlyf({".notdef": g, "A": g})
    fb.setupHorizontalMetrics({".notdef": (600, 0), "A": (600, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": sub, "psName": ps}, windows=True, mac=False)
    fb.setupOS2(fsSelection=0x20 if bold else 0x40)
    fb.setupPost()
    # like Windows' Arial: the same names in other languages, sorted after English (German, Spanish)
    for lang, txt in ((0x407, "Fett" if bold else "Standard"), (0xC0A, "Negrita" if bold else "Normal")):
        fb.font["name"].setName(txt, 2, 3, 1, lang)
    fb.save(str(path))


def test_bold_is_found_when_a_font_names_its_style_in_many_languages(tmp_path, monkeypatch):
    from udp import pdf_edit as pe
    d = tmp_path / "fonts"
    d.mkdir()
    _font(d / "rvs.ttf", "Rvtest Sans", "Regular", "RvtestSans", False)
    _font(d / "rvsbd.ttf", "Rvtest Sans", "Bold", "RvtestSans-Bold", True)
    monkeypatch.setattr(pe, "font_dirs", lambda: [str(d)])
    monkeypatch.setattr(pe.paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(pe, "_index", None)
    monkeypatch.setattr(pe, "_ps_index", None)
    e = pe.font_index()["rvtestsans"]
    assert e["regular"].endswith("rvs.ttf") and e["bold"].endswith("rvsbd.ttf")     # (before: regular only)
    ch = pe.match_font("RvtestSans", bold=True)
    assert ch.path.endswith("rvsbd.ttf") and ch.exact
    assert '"v": 4' in (tmp_path / "font_index.json").read_text(encoding="utf-8")    # (old indexes are rebuilt)


# ------------------------------------------------------------------ torrent: alerts are not kept
def test_waiting_for_the_disk_never_reads_an_old_alert():
    from udp.engine import torrent_engine as te

    class Flushed:                      # an alert: valid only until the next pop_alerts()
        def __init__(self, handle):
            self._h, self.stale = handle, False

        @property
        def handle(self):
            if self.stale:
                raise RuntimeError("Python argument types did not match C++ signature")   # (what Boost raised)
            return self._h

    class Ses:
        def __init__(self):
            self.out, self.given = [], []

        def pop_alerts(self):
            for a in self.given:
                a.stale = True
            self.given, self.out = self.out, []
            return list(self.given)

    class H:
        def __init__(self, ses, name):
            self.ses, self.name = ses, name

        def flush_cache(self):
            self.ses.out.append(Flushed(self))

    s = object.__new__(te.TorrentSession)
    s.lt = type("lt", (), {"cache_flushed_alert": Flushed})
    s.ses = Ses()
    s._alerts_mx = threading.Lock()
    s._flushed = []
    a, b = H(s.ses, "a"), H(s.ses, "b")
    s.ses.out.append(Flushed(b))                    # another torrent's alert arrives first
    assert s.wait_flushed(a, 2)
    assert s.wait_flushed(b, 2)                     # kept as a handle – not as the (now old) alert
    assert s.wait_flushed(a, 2)                     # a second finish of the same torrent ("more files later")


# ------------------------------------------------------------------ the tests stay away from the real app
def test_the_tests_have_their_own_private_channel_and_no_tray(monkeypatch):
    from udp import ipc
    assert os.environ.get("UDP_INSTANCE_TAG") and os.environ.get("UDP_NO_TRAY")
    monkeypatch.setattr(ipc.sys, "platform", "win32")
    assert ipc.address()[0].endswith("-" + ipc.instance_tag())
    monkeypatch.delenv("UDP_INSTANCE_TAG")
    assert ipc.instance_tag() == "" and not ipc.address()[0].endswith("-")      # (the app: as before)


def test_the_tests_never_write_the_browsers_registry_keys(monkeypatch):
    from udp import native_host
    monkeypatch.setattr(native_host.sys, "platform", "win32")
    assert os.environ.get("UDP_NO_BROWSER_REGISTER")
    assert native_host.register() == []


def test_a_test_window_puts_nothing_in_the_tray(qapp_85):  # noqa: F811
    from udp.gui import main_window
    assert main_window.tray_allowed() is False


def test_a_busy_port_is_noticed():
    from udp.server import LocalServer
    a = LocalServer(0)
    assert a.start()
    try:
        assert LocalServer(a.port).start() is False
    finally:
        a.stop()


# ------------------------------------------------------------------ Copy / Paste look
def _pdf(path, pages, label):
    d = fitz.open()
    for i in range(pages):
        p = d.new_page()
        p.insert_text((72, 100), f"{label} heading {i}", fontsize=20, fontname="hebo", color=(0, 0, 0.6))
        p.insert_text((72, 160), f"{label} body {i}", fontsize=11, fontname="helv")
    d.save(path)


def _editor(qapp, settings, monkeypatch):
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    pg = PdfToolsPage(settings)
    pg.resize(1366, 768)
    pg.show()
    return pg, pg.show_tool("edit")


def test_a_look_copied_in_one_pdf_is_pasted_in_another(qapp_85, settings, monkeypatch, tmp_path):  # noqa: F811
    from udp import pdf_edit as pe
    a, b = str(tmp_path / "a.pdf"), str(tmp_path / "b.pdf")
    _pdf(a, 3, "A")
    _pdf(b, 1, "B")
    pg, ed = _editor(qapp_85, settings, monkeypatch)
    ed.open_path(a)
    qapp_85.processEvents()
    head = next(x for x in pe.text_blocks(ed.session.doc, 2) if x.text.startswith("A heading"))
    ed._select(head, apply=False)
    ed.copy_look()
    ed.open_path(b)                                                  # (before: "page 2 not in document")
    qapp_85.processEvents()
    body = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("B body"))
    ed._select(body, apply=False)
    ed.paste_look()
    new = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith("B body"))
    assert abs(new.size - 20) < 0.3 and new.bold and new.color == head.color
    pg.close()


def test_a_look_is_pasted_on_several_text_boxes(qapp_85, settings, monkeypatch, tmp_path):  # noqa: F811
    from udp import pdf_edit as pe
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 100), "Title text", fontsize=20, fontname="hebo", color=(0.6, 0, 0))
    p.insert_text((72, 200), "first line", fontsize=11, fontname="helv")
    p.insert_text((72, 300), "second line", fontsize=11, fontname="helv")
    p.insert_text((72, 400), "left alone", fontsize=11, fontname="helv")
    path = str(tmp_path / "m.pdf")
    d.save(path)
    pg, ed = _editor(qapp_85, settings, monkeypatch)
    ed.open_path(path)
    qapp_85.processEvents()
    bl = {b.text.split()[0]: b for b in pe.text_blocks(ed.session.doc, 0)}
    ed._select(bl["Title"], apply=False)
    ed.copy_look()
    ed._select_many([bl["first"], bl["second"]])
    ed.paste_look()
    assert "2 of 2" in ed.result.msg.text()
    got = {b.text.split()[0]: b for b in pe.text_blocks(ed.session.doc, 0)}
    for k in ("first", "second"):
        assert abs(got[k].size - 20) < 0.3 and got[k].bold and got[k].color == "#990000", got[k]
        assert abs(got[k].rect[0] - bl[k].rect[0]) < 0.6                      # its place stays
    assert abs(got["left"].size - 11) < 0.3 and not got["left"].bold           # not selected: untouched
    pg.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own fonts")
def test_arial_and_times_have_their_bold_on_windows(monkeypatch, tmp_path):
    from udp import pdf_edit as pe
    monkeypatch.setattr(pe.paths, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(pe, "_index", None)
    monkeypatch.setattr(pe, "_ps_index", None)
    idx = pe.font_index()
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for key, f in (("arial", "arialbd.ttf"), ("timesnewroman", "timesbd.ttf")):
        if os.path.exists(os.path.join(fonts, f)):
            assert idx[key].get("bold", "").lower().endswith(f), idx.get(key)


def test_the_private_channel_can_be_started_again_after_stop(tmp_path, monkeypatch):
    """Windows: stop() left the pipe that accept() waited on open – starting it again failed ("WinError 5")."""
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    from udp import ipc
    from udp.server import LocalServer
    for _ in range(3):
        srv = LocalServer(0)
        assert srv.start_ipc()
        assert ipc.request({"cmd": "ping"}, timeout=5)["app"] == "UniversalDownloaderPro"
        chan = srv.ipc
        srv.stop()
        assert not chan.thread.is_alive()                       # (its wait ended: nothing holds the name)


def test_spaces_stay_spaces_in_a_font_that_draws_the_no_break_space_with_the_space(tmp_path):
    """Windows' Arial: U+0020 and U+00A0 share one glyph – what the editor wrote was read back with no-break spaces
    ("Keep\\xa0this\\xa0sentence": found by no search). test_phase68 on the owner's PC."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    from udp import pdf_edit as pe
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A", "space"])
    fb.setupCharacterMap({65: "A", 32: "space", 0xA0: "space"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((500, 0))
    pen.lineTo((250, 700))
    pen.closePath()
    g = pen.glyph()
    fb.setupGlyf({".notdef": g, "A": g, "space": TTGlyphPen(None).glyph()})
    fb.setupHorizontalMetrics({".notdef": (600, 0), "A": (600, 0), "space": (300, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Rvspace", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    path = tmp_path / "rvspace.ttf"
    fb.save(str(path))
    ch = pe.FontChoice("Rvspace", str(path))
    d = fitz.open()
    p = d.new_page()
    alias, _f = pe._register(p, ch, False, False)                   # a line written exactly
    p.insert_text((50, 100), "A A A", fontname=alias, fontsize=12)
    pe._write(p, fitz.Rect(50, 200, 400, 300), "A A", ch, 12, "#000000", False, False, "left")   # a paragraph
    text = p.get_text()
    assert "\xa0" not in text and "A A A" in text, repr(text)
