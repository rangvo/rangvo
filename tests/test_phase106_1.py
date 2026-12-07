"""Phase 106.1 – the owner's fixes list: the side menu marks only the page on screen (also after a click that folds
it); the Ctrl+Alt+T box can always be left (Esc watched directly, a Cancel button, closes itself after two minutes);
Clean it up runs a page at a time; a finished change is said briefly and fades, the Save button carries a dot; no
developer notes in what people read; gallery-dl only under Features & engines; the key recorder wins over the app's
own keys; About tidied; the app's own event filters step aside during a skin change; handled Windows exceptions are
no "crash"; the old name never reaches a website."""
import os
import re
import time
from pathlib import Path

import pytest

from .test_phase87 import qapp, win  # noqa: F401  (the shared main-window fixture)
from .test_phase97 import editor  # noqa: F401  (the PDF editor with a web print open)

ROOT = Path(__file__).resolve().parents[1]


def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


# ================================================================== the side menu
def test_the_menu_marks_only_the_page_on_screen(qapp, win):  # noqa: F811
    w = win
    w.show_page("downloads")
    _pump(qapp)
    other = next(it for k, it in w.nav_items.items() if k != "downloads")
    other.setSelected(True)                              # (what a click on a moving menu left behind)
    w._sync_nav()
    assert w.nav.selectedItems() == [w.nav_items["downloads"]]
    assert w.nav.currentItem() is w.nav_items["downloads"]
    w.set_nav_compact(not w._nav_compact)
    _pump(qapp, 0.3)
    assert w.nav.selectedItems() == [w.nav_items["downloads"]]


# ================================================================== the Ctrl+Alt+T box
def test_the_text_box_overlay_can_always_be_left(qapp):  # noqa: F811
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPixmap

    from udp.gui.screen_text import SnipOverlay
    pix = QPixmap(200, 150)
    pix.fill()
    o = SnipOverlay([(QRect(0, 0, 200, 150), pix)])
    got = []
    o.cancelled.connect(lambda: got.append("cancel"))
    o.show()
    _pump(qapp, 0.1)
    assert o._esc.isActive() and o._idle.isActive() and o._idle.interval() == 120_000
    assert o.cancel_b.isVisible() and o.cancel_b.text() == "Cancel"
    o.cancel_b.click()
    assert got == ["cancel"] and o._done and not o._esc.isActive() and not o._idle.isActive()
    o._cancel()                                          # (a second Cancel – or Esc after it – is harmless)
    assert got == ["cancel"]
    _pump(qapp, 0.1)


def test_the_overlay_closes_itself_when_left_alone(qapp):  # noqa: F811
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPixmap

    from udp.gui.screen_text import SnipOverlay
    pix = QPixmap(100, 100)
    o = SnipOverlay([(QRect(0, 0, 100, 100), pix)])
    got = []
    o.cancelled.connect(lambda: got.append(1))
    o._idle.setInterval(50)
    o.show()
    _pump(qapp, 0.3)
    assert got == [1]


# ================================================================== PDF: Clean it up, messages, Save dot
def test_clean_it_up_runs_a_page_at_a_time(editor):  # noqa: F811
    from udp import web_print
    app, ed = editor
    import pymupdf as fitz
    steps = list(web_print.clean_steps(fitz.open(ed.session.doc.name)))
    assert steps[-1]["page"] == steps[-1]["pages"] and all("lines" in s for s in steps)
    ed._clean_web()
    assert ed._cleaning is not None and not ed.isEnabled()      # (busy: nothing else changes the PDF)
    end = time.time() + 20
    while ed._cleaning is not None and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert ed.isEnabled() and ed.web_b.text() == "Clean it up" and not ed.result.prog.isVisible()
    assert ed.result.msg.text().startswith("Cleaned 1 page") and "press Save" not in ed.result.msg.text()
    assert ed.save_b.text() == "Save •"
    ed.undo_b.click()
    _pump(app, 0.3)
    assert ed.save_b.text() == "Save"                    # (back to what's saved: no dot)


def test_said_messages_lose_the_hints_and_fade():
    from PySide6.QtWidgets import QApplication

    from udp.gui.pdf_page import _Said
    QApplication.instance() or QApplication([])
    m = _Said()
    m.setText("Moved – press Save to keep it (Ctrl+Z undoes it).")
    assert m.text() == "Moved." and m._fade.isActive()
    m.setText("Couldn't open it: no such file")
    assert m.text() == "Couldn't open it: no such file" and not m._fade.isActive()


def test_undo_to_the_saved_state_is_clean(tmp_path):
    import pymupdf as fitz

    from udp import pdf_edit as pe
    p = tmp_path / "a.pdf"
    d = fitz.open()
    d.new_page().insert_text((72, 72), "Hello")
    d.save(p)
    s = pe.EditSession(str(p))
    s.checkpoint()
    s.dirty = True
    s.undo()
    assert not s.dirty
    s.redo()
    assert s.dirty


# ================================================================== words people read
def test_no_developer_notes_in_labels():
    from udp import app_keys as ak
    from udp import help_text
    for a in ak.ACTIONS:
        for part in a[2:]:
            if isinstance(part, str):
                assert not re.search(r"\(Phase \d+", part), a
    txt = " ".join(str(v) for v in vars(help_text).values() if isinstance(v, (str, list, tuple, dict)))
    assert not re.search(r"\(Phase \d+\)", txt)


def test_the_old_name_never_reaches_a_website():
    for f in (ROOT / "udp").rglob("*.py"):
        t = f.read_text(encoding="utf-8")
        for line in t.splitlines():
            if '"User-Agent"' in line or re.match(r"\s*_?UA\s*=", line):
                assert "UniversalDownloaderPro" not in line and "Universal Downloader Pro" not in line, (f, line)
        for word in _private_words():                           # (7 Dec 2026: the words themselves stay off GitHub)
            assert word not in t, f


def _private_words() -> list[str]:
    """Words that must never be in the code (the owner's own handles): kept in tests/private_words.txt, a file that
    stays on his PC – a public copy has none, so there the check has nothing to look for."""
    f = ROOT / "tests" / "private_words.txt"
    if not f.exists():
        return []
    return [w.strip() for w in f.read_text(encoding="utf-8").splitlines() if w.strip() and not w.startswith("#")]


# ================================================================== Settings
def test_gallery_dl_is_not_in_torrents_and_save_is_the_main_button(qapp, win):  # noqa: F811
    from PySide6.QtWidgets import QPushButton

    from udp.gui.settings_dialog import SettingsDialog
    d = SettingsDialog(win.s, win)
    assert not hasattr(d, "gdv")
    save = [b for b in d.findChildren(QPushButton) if b.text().replace("&", "") == "Save"]
    assert save and save[0].objectName() == "primary"
    assert d.sections.list.width() >= 200
    d.reject()


def test_the_key_recorder_gets_ctrl_9(qapp):  # noqa: F811
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from udp.gui.settings_dialog import KeyCaptureDialog

    class HK:
        ok, calls = True, []

        def unregister(self):
            self.calls.append("off")

        def register(self):
            self.calls.append("on")

    from PySide6.QtWidgets import QWidget
    host = QWidget()
    host._hotkey = HK()
    host.show()
    d = KeyCaptureDialog("Go to Find Files")
    assert host._hotkey.calls == ["off"]                 # (Ctrl+Alt+T let go while recording)
    ov = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_9, Qt.ControlModifier, "9")
    assert d.event(ov) and ov.isAccepted()               # (no shortcut of the app takes the key)
    d.event(QKeyEvent(QEvent.KeyPress, Qt.Key_9, Qt.ControlModifier, "9"))
    assert d.key == "Ctrl+9" and host._hotkey.calls == ["off", "on"]
    host.close()


# ================================================================== About
def test_about_is_tidy(qapp, win, monkeypatch):  # noqa: F811
    from udp.gui import main_window as mw
    seen = {}
    monkeypatch.setattr(mw._AboutBox, "exec", lambda self: seen.setdefault("box", self) and 0)
    win._about()
    box = seen["box"]
    assert "formerly" not in box.text() and "Universal Downloader Pro" not in box.text()
    assert [b.text() for b in box.buttons()][-1] == "OK" and box.ok.objectName() == "primary"
    assert box.info.isHidden()
    box.more.setChecked(True)
    assert not box.info.isHidden() and not box.copy_b.isHidden()


# ================================================================== skins
def test_the_apps_filters_step_aside_during_a_skin_change(qapp):  # noqa: F811
    from PySide6.QtCore import QObject

    from udp.gui import theme
    seen = []

    class F(QObject):
        def eventFilter(self, o, e):
            seen.append(1)
            return False
    f = F()
    theme.install_app_filter(f)
    try:
        orig = theme._apply

        def spy(app, old):
            n = len(seen)
            r = orig(app, old)
            spy.during = len(seen) - n
            return r
        theme._apply = spy
        try:
            theme.apply(qapp, "Dark")
        finally:
            theme._apply = orig
        assert spy.during == 0
        assert f in theme._APP_FILTERS
    finally:
        theme.remove_app_filter(f)
        theme.apply(qapp, "Clean")


# ================================================================== crash reports
def test_handled_windows_exceptions_are_no_crash(tmp_path, monkeypatch):
    import json

    from udp import crash
    monkeypatch.setattr(crash, "crash_dir", lambda: tmp_path)
    (tmp_path / "running.json").write_text(json.dumps({"pid": 1, "started": time.time(), "version": "x"}))
    (tmp_path / "native-1.txt").write_text(
        "Windows fatal exception: code 0xe24c4a02\n\nThread 0x1 (most recent call first):\n  File \"mpv.py\"\n\n"
        "Windows fatal exception: code 0x8001010d\n\nThread 0x1 (most recent call first):\n  File \"x.py\"\n")
    out = crash.check_last_run()
    t = out.read_text(encoding="utf-8")
    assert t.startswith("Rangvo ended without closing normally") and "WHERE IT STOPPED" not in t
    assert "2 Windows exception(s)" in t
    (tmp_path / "running.json").write_text(json.dumps({"pid": 1}))
    (tmp_path / "native-2.txt").write_text("Windows fatal exception: access violation\n\nThread 0x1:\n  File \"y\"\n")
    t = crash.check_last_run().read_text(encoding="utf-8")
    assert t.startswith("Rangvo crashed") and "access violation" in t



# ================================================================== Wikipedia
def test_wikimedia_refusal_says_the_real_reason():
    from types import SimpleNamespace as NS

    from udp import finder as fd

    def r(host, body):
        return NS(url=NS(host=host), iter_bytes=lambda n: iter([body]))
    policy = b"Please respect our robot policy https://w.wiki/4wJS when crawling us."
    assert fd._why_403(r("en.wikipedia.org", policy), fd.user_agent()) == fd.WIKI_CONTACT
    assert "even with your contact" in fd._why_403(r("en.wikipedia.org", policy), "Rangvo/2 (me@example.org)")
    assert fd._why_403(r("example.org", policy), fd.user_agent()) == "answered 403 (refused)"
    assert fd._why_403(r("en.wikipedia.org", b"Forbidden"), fd.user_agent()) == "answered 403 (refused)"
    assert "Find Files" in fd.WIKI_CONTACT and "403" in fd.WIKI_CONTACT


# ================================================================== PDF view: a PDF closed under it
def test_a_closed_pdf_is_no_pdf_for_the_view(tmp_path):
    import pymupdf as fitz
    from PySide6.QtWidgets import QApplication

    from udp.gui.pdf_page import PdfView
    QApplication.instance() or QApplication([])
    d = fitz.open()
    d.new_page()
    d.new_page()
    v = PdfView()
    v.set_doc(d)
    assert v.doc is d
    d.close()                                    # (a tool closed it – the view still held it)
    assert v.doc is None
    v.go(1)
    v.refresh()
    assert v.zoom_factor() > 0


# ================================================================== the app-wide filters: one hub, by event type
def test_one_hub_hands_events_only_to_who_asked(qapp):  # noqa: F811
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QWidget

    from udp.gui import theme

    class Keys(QObject):
        seen = []

        def eventFilter(self, o, e):
            self.seen.append(e.type())
            return False
    k = Keys()
    theme.install_app_filter(k, (QEvent.KeyPress,))
    try:
        w = QWidget()
        w.show()
        w.resize(200, 100)
        _pump(qapp, 0.1)
        assert QEvent.KeyPress not in Keys.seen and not Keys.seen       # (paints, resizes … never reached it)
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        QTest.keyClick(w, Qt.Key_A)
        assert Keys.seen and set(Keys.seen) == {QEvent.KeyPress}
        hub = theme._HUB
        assert hub is not None and k in hub.by_type[QEvent.KeyPress]
    finally:
        theme.remove_app_filter(k)
    assert k not in theme._HUB.by_type.get(QEvent.KeyPress, [])
    w.close()


# ================================================================== DuckDuckGo's robot check is not "nothing found"
def test_duckduckgos_robot_check_is_said(monkeypatch):
    import ddgs
    from ddgs.exceptions import DDGSException

    from udp import finder as fd
    from udp import finder_personal as fpers
    monkeypatch.delenv("UDP_NO_WEB_SEARCH", raising=False)

    class Nothing:
        def __init__(self, *a, **k):
            pass

        def text(self, *a, **k):
            raise DDGSException("No results found.")
    monkeypatch.setattr(ddgs, "DDGS", Nothing)
    fpers._paused["until"] = 0.0
    try:
        monkeypatch.setattr(fpers, "_robot_check", lambda q, s=None: False)
        assert fpers._ddg("gita") == []                           # (really nothing: nothing, as before)
        monkeypatch.setattr(fpers, "_robot_check", lambda q, s=None: True)
        res = fd.search("gita", "documents", ["duckduckgo"])
        assert "robot check" in res.busy["DuckDuckGo"] and fpers.paused_for() > 500
        res = fd.search("gita", "documents", ["duckduckgo"])
        assert "robot check" in res.busy["DuckDuckGo"] and "resting" in res.busy["DuckDuckGo"]
    finally:
        fpers._paused["until"] = 0.0


# ================================================================== found on the owner's PC after 2.66.1
def test_reports_hide_the_home_folder_however_it_is_written(monkeypatch):
    import json

    from udp import crash
    home = os.path.expanduser("~")
    text = json.dumps({"download_dir": os.path.join(home, "Downloads")}) + " " + home + "/x"
    out = crash.scrub(text)
    assert home not in out and out.count("~") == 2
    assert json.loads(out[:out.index("}") + 1])["download_dir"].startswith("~")


def test_key_text_keeps_ctrl_with_a_number(qapp):  # noqa: F811
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from udp.player_keys import key_text
    assert key_text(QKeyEvent(QEvent.KeyPress, Qt.Key_9, Qt.ControlModifier, "9")) == "Ctrl+9"
    assert key_text(QKeyEvent(QEvent.KeyPress, Qt.Key_BraceLeft, Qt.ShiftModifier, "{")) == "{"
    assert key_text(QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.ShiftModifier, "A")) == "Shift+A"
