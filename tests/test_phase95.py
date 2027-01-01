"""Phase 95 – one organism (the owner's Fixes list, the app-wide part): the phone remote's real problem found and
fixable ("Check the remote"); skins change at once (icons, styles, title bar) with a designer's dark; slider handles
with a soft shadow; every table fits; Settings never cuts its right side off; the menu always matches the page;
the graphics card said honestly everywhere; engine updates without pip's warnings; kind to scanners; Ctrl+Z in the
Reader and the file lists; Link Grabber saves a page as PDF; freezes outside the app's code said so."""
import os
import subprocess
import time
from types import SimpleNamespace

import pymupdf as fitz
import pytest

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


# ------------------------------------------------------------------ the remote
def _fake_windows(monkeypatch, lc, rules=None, category=0):
    """Windows' network list and firewall rules as the registry holds them (Phase 95.1: read, no PowerShell)."""
    import struct
    nl = lc.NETLIST
    when = struct.pack("<8H", 2026, 11, 1, 23, 23, 58, 0, 0)
    keys = {f"{nl}\\Signatures\\Unmanaged": ["SIG1", "SIG2"], f"{nl}\\Signatures\\Managed": [],
            f"{nl}\\Profiles": ["{AAA}", "{BBB}"]}
    vals = {f"{nl}\\Signatures\\Unmanaged\\SIG1": {"ProfileGuid": "{AAA}", "DefaultGatewayMac": bytes.fromhex("a0b1c2d3e4f5")},
            f"{nl}\\Signatures\\Unmanaged\\SIG2": {"ProfileGuid": "{BBB}", "DefaultGatewayMac": bytes.fromhex("010203040506")},
            f"{nl}\\Profiles\\{{AAA}}": {"ProfileName": "Network", "Category": category, "DateLastConnected": when},
            f"{nl}\\Profiles\\{{BBB}}": {"ProfileName": "Cafe", "Category": 0, "DateLastConnected": when},
            lc.FW_RULES: rules if rules is not None else {
                "{r1}": r"v2.31|Action=Block|Active=TRUE|Dir=In|Protocol=6|Profile=Public|App=C:\Rangvo\python.exe|Name=python.exe|",
                "{r2}": r"v2.31|Action=Allow|Active=TRUE|Dir=In|Protocol=6|Profile=Private|App=C:\Rangvo\python.exe|Name=python.exe|"}}
    monkeypatch.setattr(lc, "IS_WIN", True)
    monkeypatch.setattr(lc, "_reg_keys", lambda path: keys.get(path, []))
    monkeypatch.setattr(lc, "_reg_values", lambda path: vals.get(path))
    monkeypatch.setattr(lc, "gateways", lambda: ["192.168.1.1"])
    monkeypatch.setattr(lc, "mac_of", lambda ip: "a0-b1-c2-d3-e4-f5")
    monkeypatch.setattr(lc, "program", lambda: r"C:\Rangvo\python.exe")
    monkeypatch.setattr(lc, "addresses", lambda gws=None: [{"ip": "192.168.1.7", "alias": "", "virtual": False,
                                                            "gateway": "192.168.1.1"}])
    return vals


def test_check_the_remote_finds_a_public_home_network_and_offers_the_fix(monkeypatch):
    from udp import lan_check as lc
    _fake_windows(monkeypatch, lc)
    monkeypatch.setattr(lc, "listening", lambda port, host="127.0.0.1", timeout=2.0: False)
    assert lc.profiles() == [{"name": "Network", "category": "Public", "alias": ""}]      # (by the router's MAC)
    assert lc.public_networks() == ["Network"]
    s = SimpleNamespace(remote_enabled=True, remote_port=47124, lan_trusted=[], lan_allow_public=False)
    got = lc.diagnose(s, running=False)
    fixes = [r["fix"] for r in got]
    assert fixes[0] == "" and "private" in fixes and "firewall" in fixes and "restart" in fixes
    pub = next(r for r in got if r["fix"] == "private")
    assert pub["net"] == "Network" and "Public" in pub["text"]
    fw = next(r for r in got if r["fix"] == "firewall")
    assert "blocks" in fw["text"] and fw["blocks"]
    ip = next(r for r in got if r.get("ip"))
    assert ip["ip"] == "192.168.1.7" and "http://192.168.1.7:47124/" in ip["text"]
    s.lan_trusted = ["Network"]                                          # trusted in the app: no longer the problem
    assert "private" not in [r["fix"] for r in lc.diagnose(s, running=False)]
    s.remote_enabled = False
    assert lc.diagnose(s, running=False)[0]["fix"] == "switch_on"


def test_the_firewall_rules_and_the_route_table_are_read_as_windows_keeps_them(monkeypatch):
    import socket
    import struct
    from udp import lan_check as lc
    _fake_windows(monkeypatch, lc, rules={"x": "v2.31|Action=Allow|Active=TRUE|Dir=In|Protocol=6|LPort=47124|"
                                               "Profile=Private|App=C:\\Rangvo\\python.exe|Name=Rangvo phone remote|"},
                  category=1)
    assert lc.firewall_state(47124) == {"allow": True, "blocks": [], "known": True}
    assert lc.firewall_state(47125)["allow"] is False
    monkeypatch.setattr(lc, "_reg_values", lambda path: None)              # (rules that can't be read: said so)
    assert lc.firewall_state(47124)["known"] is False

    def row(dest, mask, hop, metric):
        ip = lambda t: struct.unpack("<I", socket.inet_aton(t))[0]          # noqa: E731
        return struct.pack("<14I", ip(dest), ip(mask), 0, ip(hop), 7, 4, 3, 0, 0, metric, 0, 0, 0, 0)
    raw = struct.pack("<I", 3) + row("0.0.0.0", "0.0.0.0", "10.0.0.1", 50) + \
        row("192.168.56.0", "255.255.255.0", "0.0.0.0", 5) + row("0.0.0.0", "0.0.0.0", "192.168.1.1", 25)
    assert lc._default_routes(raw) == ["192.168.1.1", "10.0.0.1"]           # (the best route first; no LAN routes)
    assert lc.netsh_allow_args(47124, False, r"C:\Rangvo\python.exe") == (
        'advfirewall firewall add rule name="Rangvo phone remote" dir=in action=allow protocol=TCP localport=47124 '
        'profile=private program="C:\\Rangvo\\python.exe" enable=yes')


def test_no_powershell_when_the_app_starts_or_settings_opens(app, settings, tmp_path, monkeypatch):
    """Phase 95.1 (the owner's antivirus quarantined Windows PowerShell "while opening the app"): starting the app,
    the network check, the remote check, the graphics card and Settings start no PowerShell – and nothing in the
    app sends an encoded command."""
    import pathlib
    from udp import hardware, lan_check as lc, system
    from udp.gui import bridge
    from udp.gui.settings_dialog import SettingsDialog
    started = []
    real_popen, real_run = subprocess.Popen, subprocess.run
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **k: started.append(cmd) or real_popen(cmd, *a, **k))
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: started.append(cmd) or real_run(cmd, *a, **k))
    _fake_windows(monkeypatch, lc)
    monkeypatch.setattr(system, "IS_WIN", True)
    monkeypatch.setattr(bridge, "run_in_thread", lambda fn, ok, bad=None: ok(fn()))
    assert system.public_networks() == ["Network"]
    hardware._gpus()
    settings.remote_enabled = True
    w = _window(app, settings, tmp_path)
    w._when_home_network("The phone remote", lambda: None)
    d = SettingsDialog(w.s, w)
    d.show()
    pump(app, 0.3)
    d.close()
    _close(w)
    exe = [os.path.basename(str(c[0] if isinstance(c, (list, tuple)) else str(c).split()[0])).lower() for c in started]
    assert not [e for e in exe if e.startswith(("powershell", "pwsh", "cmd"))]        # (the program, not paths)
    root = pathlib.Path(lc.__file__).parent
    for f in root.rglob("*.py"):
        assert "-EncodedCommand" not in f.read_text(encoding="utf-8"), f


def test_a_refused_text_delete_is_said_plainly_not_an_unexpected_error(app, settings, tmp_path, monkeypatch):
    """Fix 2.55.1 (his log, 22–23 Nov: 8 × "Unexpected error" from Delete on a text box whose neighbour would have
    lost letters): the refusal is said in the tool with the way out, and the page stays as it was."""
    from udp import pdf_edit as pe
    from .test_phase34 import _open
    from .test_phase94 import web_page
    page, ed = _open(app, settings, web_page(tmp_path / "w.pdf", form_too=True))
    try:
        blk = pe.hit(ed.session.doc, 0, 60, 60)
        assert isinstance(blk, pe.TextBlock)
        ed._select(blk, apply=False)
        before = ed.session.doc[0].get_text()

        def refuse(*a, **k):
            raise ValueError("Changing this text would also remove “sons of” next to it, so it wasn't changed.")
        monkeypatch.setattr(pe, "replace_text", refuse)
        ed._delete_selection()                                          # (no exception reaches Qt)
        pump(app, 0.1)
        assert "wasn't changed" in ed.result.msg.text() and "Erase area" in ed.result.msg.text()
        assert ed.session.doc[0].get_text() == before
    finally:
        ed.session.dirty = False
        page.close()


def test_the_scanner_gets_its_script_through_its_input_not_encoded(monkeypatch):
    from udp import scanner as sc
    from udp import wincom
    monkeypatch.setattr(wincom, "available", lambda: False)      # (Phase 96: COM is used first; this is the fallback)
    seen = {}

    class P:
        def communicate(self, input=None, timeout=None):
            seen["input"] = input
            return b"PAGE\tC:\\x.png\t300\r\n", b""
    monkeypatch.setattr(sc.subprocess, "Popen", lambda cmd, **k: seen.update(cmd=cmd, env=k["env"]) or P())
    out = sc._run_script(["-Mode", "flatbed", "-Dpi", "600"], 5)
    assert out.startswith("PAGE") and seen["cmd"][-2:] == ["-Command", "-"]
    assert "-EncodedCommand" not in seen["cmd"] and seen["env"]["UDP_SCAN_DPI"] == "600"
    text = seen["input"].decode("ascii")
    assert text.startswith("& {\r\n") and text.endswith("\r\n}\r\n\r\n") and "600" not in text


def test_a_public_network_shows_a_bar_that_stays_and_a_trusted_one_starts(app, settings, tmp_path, monkeypatch):
    from udp import system
    from udp.gui import bridge
    w = _window(app, settings, tmp_path)
    monkeypatch.setattr(system, "public_networks", lambda: ["Network"])
    monkeypatch.setattr(bridge, "run_in_thread", lambda fn, ok, bad=None: ok(fn()))
    started, opened = [], []
    w.open_settings = lambda section="": opened.append(section)
    w._when_home_network("The phone remote", lambda: started.append(1))
    bar = w.next_bar
    assert bar.isVisible() and "Public" in bar.text.text() and not bar.timer.isActive() and not started
    assert bar.buttons[0].text() == "Check the remote"
    bar.buttons[0].click()
    assert opened == ["Remote"] and not bar.isVisible()
    w.s.lan_trusted = ["Network"]
    w._when_home_network("The phone remote", lambda: started.append(1))
    assert started == [1]
    _close(w)


# ------------------------------------------------------------------ skins
def test_icons_styles_and_pictures_follow_the_skin_without_a_restart(app, settings, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel, QMessageBox, QToolButton
    from udp.gui import theme
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: told.append(a))
    w = _window(app, settings, tmp_path)
    b = QToolButton()
    b.setIcon(theme.icon("refresh"))
    lab = QLabel("warning")
    lab.setStyleSheet(f"color: {theme.MUTED}; background: {theme.PANEL};")
    pic = QLabel()
    theme.icon_pixmap(pic, "refresh", theme.ACCENT, size=24)

    def colours(img):
        return {img.pixelColor(x, y).name() for x in range(img.width()) for y in range(img.height())
                if img.pixelColor(x, y).alpha() > 220}
    assert theme.TEXT in colours(b.icon().pixmap(32, 32).toImage())
    widgets = len(app.allWidgets())                    # (Qt restyles every widget ever shown – also the windows earlier
    took = w.change_skin("Dark")                       #  tests left behind; the app's own part must stay in proportion)
    assert took < 3 + 0.004 * widgets and not told and "Skin changed" in w.statusBar().currentMessage()
    assert theme.TEXT == theme.SKINS["Dark"]["TEXT"] and theme.TEXT in colours(b.icon().pixmap(32, 32).toImage())
    assert theme.MUTED in lab.styleSheet() and theme.PANEL in lab.styleSheet()
    assert theme.ACCENT in colours(pic.pixmap().toImage())
    nav = w.nav_items["downloads"].icon().pixmap(24, 24).toImage()
    assert theme.NAV_TEXT in colours(nav)                                # (the side menu: its own colour)
    w.change_skin("Clean")
    _close(w)


def test_the_designer_dark_is_neutral_and_readable():
    from PySide6.QtGui import QColor
    from udp.gui import theme
    d = theme.SKINS["Dark"]

    def lum(c):
        q = QColor(c)
        out = []
        for v in (q.redF(), q.greenF(), q.blueF()):
            out.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]

    def ratio(a, b):
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)
    for k in ("BG", "PANEL", "PANEL_2", "NAV_BG", "CANVAS", "BORDER"):
        q = QColor(d[k])
        assert max(q.red(), q.green(), q.blue()) - min(q.red(), q.green(), q.blue()) <= 6, k   # (no blue cast)
    assert lum(d["CANVAS"]) < lum(d["NAV_BG"]) < lum(d["BG"]) < lum(d["PANEL"]) < lum(d["PANEL_2"])
    assert ratio(d["TEXT"], d["PANEL"]) > 12 and ratio(d["MUTED"], d["PANEL"]) > 6
    assert ratio(d["NAV_TEXT"], d["NAV_BG"]) > 12


def test_the_paper_skin_tool_list_is_readable():
    from udp.gui import theme
    theme.set_skin("Paper")
    try:
        qss = theme.build_qss()
        rule = qss[qss.index("QTreeWidget#toolNav {"):]
        assert rule.split("}", 1)[0].count(theme.PANEL) and theme.NAV_BG not in rule.split("}", 1)[0]
    finally:
        theme.set_skin("Clean")


def test_slider_handles_have_a_soft_shadow(tmp_path):
    from PIL import Image
    from udp.gui import theme
    f = tmp_path / "knob.png"
    theme.knob_png(f, "#b0b5bd", 1.0, "#ffffff", shadow=90)
    assert (tmp_path / "knob@2x.png").exists()
    im = Image.open(f).convert("RGBA")
    assert im.size == (22, 22)
    c = 11
    assert im.getpixel((c, c))[:3] == (255, 255, 255)                     # the white knob
    below, above = im.getpixel((c, c + 10))[3], im.getpixel((c, c - 10))[3]
    assert below > above >= 0 and below > 0                               # the shadow falls below it
    qss = theme._qss_with_images()
    assert "QSlider::handle:horizontal { image: url(" in qss and "knob_hover" in qss


# ------------------------------------------------------------------ tables, Settings, the menu
def test_a_too_wide_table_fits_and_its_rows_fit_their_boxes(app):
    from PySide6.QtWidgets import QComboBox, QHeaderView, QLineEdit, QTableWidget
    from udp.gui.table_fit import fit
    t = QTableWidget(2, 6)
    t.setHorizontalHeaderLabels(["On", "Name", "Category", "File types", "Folder", "Delete the original"])
    for r in range(2):
        t.setCellWidget(r, 1, QLineEdit("a long rule name " * 3))
        t.setCellWidget(r, 2, QComboBox())
        t.cellWidget(r, 2).addItems(["Video", "Music"])
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.resize(560, 220)
    t.show()
    pump(app, 0.3)
    fit(t)
    hh = t.horizontalHeader()
    assert hh.length() <= t.viewport().width() + 2
    assert all(t.rowHeight(r) >= t.cellWidget(r, 2).sizeHint().height() for r in range(2))
    t.close()


def test_settings_never_hides_its_right_side(app, settings):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QScrollArea
    from udp.gui.settings_dialog import SettingsDialog
    d = SettingsDialog(settings)
    for i in range(d.sections.count()):                                  # (Phase 140: a section is made when it is opened)
        d.sections.setCurrentIndex(i)
    areas = d.findChildren(QScrollArea)
    assert areas and all(a.horizontalScrollBarPolicy() == Qt.ScrollBarAsNeeded for a in areas if a.widget())
    long_ones = [lab for lab in d.findChildren(QLabel) if len(lab.text()) > 60 and lab.pixmap().isNull()]
    assert long_ones and all(lab.wordWrap() for lab in long_ones)
    from PySide6.QtWidgets import QListWidget
    nav = [lst for lst in d.findChildren(QListWidget) if lst.objectName() == "nav"]
    assert nav and nav[0].horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
    d.close()


def test_the_menu_always_shows_the_page_on_screen(app, settings, tmp_path, monkeypatch):
    w = _window(app, settings, tmp_path)
    w.show_page("pdf")
    pump(app, 0.2)
    monkeypatch.setattr(w, "need_pack", lambda pack: False)
    w.s.packs = ["core", "pdf"]                                          # (Images belongs to a pack not chosen)
    w.nav.setCurrentItem(w.nav_items["images"])                          # (a click on Images …)
    pump(app, 0.1)
    assert w.current_page() == "pdf" and w.nav.currentItem() is w.nav_items["pdf"]
    w.s.packs = []
    monkeypatch.setattr(w, "page", lambda key: (_ for _ in ()).throw(RuntimeError("couldn't build")))
    w.show_page("library")                                               # (a page that can't be made)
    assert w.nav.currentItem() is w.nav_items["pdf"] and "couldn't be opened" in w.statusBar().currentMessage()
    _close(w)


# ------------------------------------------------------------------ the graphics card
def test_the_graphics_card_is_said_the_same_way_everywhere(monkeypatch):
    from udp import converter as cv
    assert cv.gpu_summary(("h264_nvenc", "hevc_nvenc")) == "NVIDIA – H.264, HEVC"
    assert cv.gpu_summary(("h264_qsv",)) == "Intel – H.264"
    txt = cv.gpu_summary((), "Driver does not support the required nvenc API version")
    assert txt.startswith("Not available on this PC – Driver") and "processor" in txt

    class R:
        def __init__(self, rc, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    def run(cmd, **k):
        if "-encoders" in cmd:
            return R(0, " V....D h264_nvenc  NVIDIA NVENC H.264\n V....D hevc_nvenc\n")
        return R(1, "", "[h264_nvenc @ 0x1] Driver does not support the required nvenc API version. Required: 13.0 "
                        "Found: 12.1\n[h264_nvenc @ 0x1] The minimum required Nvidia driver for nvenc is 570.0\n")
    monkeypatch.setattr(cv.subprocess, "run", run)
    cv.gpu_report.cache_clear()
    try:
        rep = cv.gpu_report()
        assert rep["encoders"] == () and rep["reason"].startswith("Driver does not support")
        assert cv.available_gpu_encoders() == () and cv.gpu_known() == ()
    finally:
        cv.gpu_report.cache_clear()


def test_settings_says_what_the_card_can_do_and_keeps_the_choice(app, settings, monkeypatch):
    from udp import converter as cv
    from udp.gui import bridge
    from udp.gui.settings_dialog import SettingsDialog
    monkeypatch.setattr(cv, "gpu_report", lambda: {"encoders": (), "reason": "no graphics-card video encoder"})
    monkeypatch.setattr(bridge, "run_in_thread", lambda fn, ok, bad=None: ok(fn()))
    settings.use_gpu = True
    d = SettingsDialog(settings)
    assert not d.gpu.isEnabled() and not d.gpu.isChecked() and "Not available" in d.gpu_state.text()
    assert d.result_settings().use_gpu is True                           # (the choice made before is kept)
    d.close()


# ------------------------------------------------------------------ engine updates
def test_an_engine_update_says_plainly_what_happened(monkeypatch, tmp_path):
    import sys
    from udp import system
    site = tmp_path / "Lib" / "site-packages"
    (site / "~t_dlp-2026.8.19.dist-info").mkdir(parents=True)
    (site / "yt_dlp").mkdir()
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    import site as _site
    monkeypatch.setattr(_site, "getsitepackages", lambda: [str(site)])
    outs = iter([
        SimpleNamespace(returncode=0, stdout="WARNING: Ignoring invalid distribution ~t_dlp\n"
                                             "Successfully installed gallery-dl-1.32.20\n", stderr=""),
        SimpleNamespace(returncode=0, stdout="Requirement already satisfied: yt-dlp in c:\\x (2026.11.20)\n",
                        stderr="WARNING: Ignoring invalid distribution ~t_dlp"),
        SimpleNamespace(returncode=1, stdout="", stderr="ERROR: Could not install packages due to an OSError\n")])
    monkeypatch.setattr(system.subprocess, "run", lambda *a, **k: next(outs))
    assert system.pip_upgrade("gallery-dl") == (True, "gallery-dl updated to 1.32.20.")
    assert not (site / "~t_dlp-2026.8.19.dist-info").exists() and (site / "yt_dlp").exists()
    assert system.pip_upgrade("yt-dlp") == (True, "yt-dlp is already the newest (2026.11.20).")
    ok, msg = system.pip_upgrade("yt-dlp")
    assert not ok and "OSError" in msg and "WARNING" not in msg


# ------------------------------------------------------------------ scanners
def test_one_scan_at_a_time_and_a_warming_scanner_gets_one_more_try(monkeypatch, tmp_path):
    from udp import scanner as sc
    calls = []

    def slow(*a, **k):
        calls.append(a)
        if len(calls) == 1:
            raise sc.ScanError(sc._ERRORS["80210007"])
        return ["page.png"]
    monkeypatch.setattr(sc, "_scan", slow)
    monkeypatch.setattr(sc, "WARMING_WAIT_S", 0.01)
    assert sc.scan(str(tmp_path), mode="flatbed") == ["page.png"] and len(calls) == 2
    sc.ONE_AT_A_TIME.acquire()
    try:
        with pytest.raises(sc.ScanError, match="already running"):
            sc.scan(str(tmp_path))
    finally:
        sc.ONE_AT_A_TIME.release()
    assert sc.MAX_PASSES == 4 and sc.PASS_PAUSE_MS >= 1000


def test_a_slow_scan_is_never_cut_off_half_way(monkeypatch):
    from udp import scanner as sc
    from udp import wincom
    monkeypatch.setattr(wincom, "available", lambda: False)      # (Phase 96: COM is used first; this is the fallback)
    killed = []

    class P:
        def communicate(self, input=None, timeout=None):
            raise subprocess.TimeoutExpired("powershell", timeout)

        def kill(self):
            killed.append(1)
    monkeypatch.setattr(sc.subprocess, "Popen", lambda *a, **k: P())
    with pytest.raises(sc.ScanError, match="left to finish by itself"):
        sc._run_script(["-Mode", "flatbed"], 5)
    assert not killed


# ------------------------------------------------------------------ undo in the Reader and the file lists
def test_reader_marks_can_be_undone_and_redone(app, settings, tmp_path):
    from udp.gui.library_page import LibraryPage
    f = tmp_path / "book.pdf"
    d = fitz.open()
    for i in range(3):
        d.new_page().insert_text((72, 100), f"Page {i + 1} – words to mark", fontsize=14)
    d.save(str(f))
    page = LibraryPage(settings)
    page.resize(1200, 800)
    page.show()
    b = page.lib.add(str(f))
    page.open_book(b.id)
    assert wait(app, lambda: page.stack.currentWidget() is page.reader, 20)
    r = page.reader
    r.doc.doc[0].add_highlight_annot(fitz.Rect(70, 85, 300, 105))
    r._annotated(0)
    r.doc.doc[0].add_underline_annot(fitz.Rect(70, 85, 300, 105))
    r._annotated(0)
    assert len(list(r.doc.doc[0].annots())) == 2
    assert r.undo_mark() and len(list(r.doc.doc[0].annots())) == 1
    assert r.undo_mark() and len(list(r.doc.doc[0].annots())) == 0 and not r.dirty
    assert not r.undo_mark()
    assert r.redo_mark() and len(list(r.doc.doc[0].annots())) == 1 and r.dirty
    r.dirty = False
    r.close_book()
    page.close()


def test_files_taken_off_a_list_come_back_with_ctrl_z(app, settings, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from udp.gui.images_page import ImageList
    lst = ImageList()
    lst.show()
    files = []
    for n in ("a.png", "b.png", "c.png"):
        p = tmp_path / n
        p.write_bytes(b"x")
        files.append(str(p))
    from udp.gui import pathlist
    for p in files:
        lst.addItem(pathlist.make_item(p))
    pump(app, 0.05)
    lst.setCurrentRow(1)
    lst.item(1).setSelected(True)
    QTest.keyClick(lst, Qt.Key_Delete)
    pump(app, 0.05)
    assert lst.count() == 2
    QTest.keyClick(lst, Qt.Key_Z, Qt.ControlModifier)
    assert [lst.item(i).text() for i in range(lst.count())] == files
    QTest.keyClick(lst, Qt.Key_Y, Qt.ControlModifier)
    assert lst.count() == 2
    lst.close()


# ------------------------------------------------------------------ Link Grabber: a page as PDF
def test_link_grabber_saves_the_page_as_pdf(app, settings, tmp_path):
    from udp.db import Database
    from udp.gui.grabber_tab import GrabberTab
    from udp.manager import DownloadManager
    from udp.models import Kind
    settings.download_dir = str(tmp_path / "dl")
    m = DownloadManager(settings, Database(tmp_path / "g.db"), autostart_loop=False)
    m.stop_queue()
    added = []
    m.add = lambda url, **k: added.append((url, k))
    g = GrabberTab(m, settings)
    g.input.setPlainText("https://www.casemine.com/judgement/in/some-order")
    g.save_page_pdf()
    assert added[0][0] == "https://www.casemine.com/judgement/in/some-order"
    assert added[0][1]["kind"] == Kind.ARTICLE.value and added[0][1]["article_format"] == "pdf"
    g.input.setPlainText("two https://a.org/x https://b.org/y")
    g.save_page_pdf()
    assert len(added) == 1 and "one web page" in g.status.text()


def test_a_page_built_by_scripts_is_printed_and_a_wall_is_said_plainly(settings, tmp_path, monkeypatch):
    from udp import article, pdf_convert
    from udp.engine import article_engine as ae
    from udp.engine.http_engine import DownloadError
    from udp.models import DownloadItem, Kind
    settings.download_dir = str(tmp_path)
    settings.use_categories = False
    monkeypatch.setattr(article, "fetch", lambda *a, **k: (_ for _ in ()).throw(
        article.ArticleError("No article text was found on this page …")))
    text = {"t": "RAM CHANDRA MAHATO v. SADHAN CHAKRABORTY. " + "The court held that the order stands. " * 40}

    def printed(url, out, timeout=90):
        d = fitz.open()
        d.new_page().insert_textbox(fitz.Rect(40, 40, 560, 800), text["t"], fontsize=9)
        d.save(out)
        return out
    monkeypatch.setattr(pdf_convert, "web_to_pdf", printed)
    item = DownloadItem(url="https://www.casemine.com/judgement/in/ram-chandra-mahato", kind=Kind.ARTICLE.value,
                        article_format="pdf")
    path = ae.ArticleDownloader(item, settings).run()
    assert path.endswith(".pdf") and "ram chandra mahato" in os.path.basename(path)
    assert "SADHAN" in fitz.open(path)[0].get_text() and "browser shows" in item.note
    text["t"] = "Just a moment... Verify you are human by completing the action below."
    item2 = DownloadItem(url="https://www.casemine.com/judgement/in/other", kind=Kind.ARTICLE.value,
                         article_format="pdf")
    with pytest.raises(DownloadError, match="verify you are human"):
        ae.ArticleDownloader(item2, settings).run()
    assert not [f for f in os.listdir(tmp_path) if "other" in f]          # (the wall isn't kept as a "PDF")


# ------------------------------------------------------------------ freezes
def test_a_freeze_outside_the_apps_code_is_said_so(tmp_path):
    from udp.gui.idle_work import FreezeWatch
    fw = FreezeWatch.__new__(FreezeWatch)
    fw.log_path = tmp_path / "freezes.log"
    fw.reported = 0
    fw.KEEP = 20
    fw.write(11.0, "(the app's own code was idle – Windows or Qt held the window …)\n  main.py, in main\n")
    assert "own code was idle" in fw.log_path.read_text(encoding="utf-8")


# ------------------------------------------------------------------ helpers
def _window(app, settings, tmp_path):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    settings.download_dir = str(tmp_path / "dl")
    db = Database(tmp_path / "w.db")
    m = DownloadManager(settings, db, autostart_loop=False)
    m.stop_queue()
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    pump(app, 0.2)
    return w


def _close(w):
    w._quitting = True
    w.close()
