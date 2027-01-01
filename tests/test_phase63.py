"""Phase 63: you can see what happens after "Download this" (Checking… → Downloading 45 % → Open / Show in folder)
and whether you have a file already; Settings → Keys & tips holds every shortcut of the app (the changeable ones
can get other keys), the mouse and touchpad and the "how to use" notes that filled the tools' screens; no button is
only a picture without a word."""
import os

import pytest
from PySide6.QtWidgets import QAbstractButton

from udp import finder as fd

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


# ================================================================== the key registry
def test_every_shortcut_is_listed_once_and_readable():
    from PySide6.QtGui import QKeySequence
    from udp import app_keys as ak
    ids = [a for a, *_ in ak.ACTIONS]
    assert len(ids) == len(set(ids)) and set(ak.AREA_OF.values()) <= set(ak.AREA_NAMES)
    for a, _area, _label, keys, _c in ak.ACTIONS:
        for k in keys:
            assert k == "Double-click" or not QKeySequence(k).isEmpty(), (a, k)
    m = ak.keymap({"app.settings": ["ctrl+alt+s"], "downloads.remove": ["X"], "nonsense": ["Y"]})
    assert m["app.settings"] == ["Ctrl+Alt+S"] and m["downloads.remove"] == ["Del"]     # fixed keys stay
    assert ak.overrides(m) == {"app.settings": ["Ctrl+Alt+S"]}
    # a clash: the same area, or anything against an "everywhere" key
    assert ak.clash(ak.keymap({}), "pdf.print", "Ctrl+Z") == "pdf.undo"
    assert ak.clash(ak.keymap({}), "editor.save", "Ctrl+K") == "app.global_search"      # (Phase 106: Find anything)
    assert ak.clash(ak.keymap({}), "editor.save", "Ctrl+P") == ""              # PDF tools' print – elsewhere
    assert {"pdf", "pages", "scan", "editor", "finder"} <= set(ak.TIPS)


def test_keys_and_tips_in_settings(app, settings, monkeypatch):  # noqa: F811
    from udp.gui import settings_dialog as sd
    dlg = sd.SettingsDialog(settings)
    names = [dlg.sections.tabText(i) for i in range(dlg.sections.count())]
    assert "Help & tips" in names and "Player keys" not in names      # (Phase 88: "Keys & tips" → "Help & tips")
    dlg.show_section("Keys & tips", "pdf")
    assert dlg.sections.list.currentItem().text() == "Help & tips"
    assert dlg.keys_area.currentData() == "pdf" and not dlg.player_box.isVisibleTo(dlg)
    ed = dlg.app_shortcuts
    shown = [ed.rows[r][0] for r in range(ed.table.rowCount()) if not ed.table.isRowHidden(r)]
    assert shown and all(a.startswith("pdf.") for a in shown)
    assert "Click a piece of text on the page and type" in dlg.tips.toPlainText()
    assert "Ctrl + mouse wheel" in dlg.tips.toPlainText()
    dlg.keys_area.setCurrentIndex(dlg.keys_area.findData(""))
    assert dlg.player_box.isVisibleTo(dlg) and all(not ed.table.isRowHidden(r) for r in range(ed.table.rowCount()))

    class Fake:
        def __init__(self, key="", cleared=False):
            self.key, self.cleared = key, cleared

        def exec(self):
            return True
    row = {a: i for i, (a, *_r) in enumerate(ed.rows)}
    monkeypatch.setattr(sd, "KeyCaptureDialog", lambda *_a, **_k: Fake("Ctrl+Alt+S"))
    ed._edit(row["app.settings"], 2)
    assert ed.map["app.settings"] == ["Ctrl+Alt+S"]
    ed._edit(row["downloads.remove"], 2)                     # fixed: nothing happens
    assert ed.map["downloads.remove"] == ["Del"]
    asked = []
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.question",
                        lambda *a, **k: asked.append(a[2]) or 16384)        # Yes
    monkeypatch.setattr(sd, "KeyCaptureDialog", lambda *_a, **_k: Fake("Ctrl+Z"))
    ed._edit(row["pdf.print"], 3)                            # Ctrl+Z is Undo there: taken from it
    assert "Undo" in asked[0] and ed.map["pdf.print"] == ["Ctrl+P", "Ctrl+Z"] and ed.map["pdf.undo"] == []
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.information", lambda *a, **k: asked.append(a[2]))
    monkeypatch.setattr(sd, "KeyCaptureDialog", lambda *_a, **_k: Fake("Del"))
    ed._edit(row["pages.duplicate"], 2)                      # Del is a fixed key there: refused
    assert "can't be changed" in asked[-1] and ed.map["pages.duplicate"] == ["Ctrl+D"]
    dlg._save()
    assert dlg.result_settings().app_keys["app.settings"] == ["Ctrl+Alt+S"]
    dlg.close()


def _keys_on(widget):
    from PySide6.QtGui import QShortcut
    return {sc.key().toString() for sc in widget.findChildren(QShortcut) if sc.isEnabled()}


def test_changed_keys_are_used(app, settings, tmp_path):  # noqa: F811
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.gui.pdf_page import PdfToolsPage
    from udp.manager import DownloadManager
    settings.app_keys = {"app.settings": ["Ctrl+Alt+S"], "pdf.undo": ["Ctrl+Alt+Z"]}
    db = Database(str(tmp_path / "k.db"))
    win = MainWindow(DownloadManager(settings, db, autostart_loop=False), ConverterQueue(settings, db), Bridge())
    keys = {sc.key().toString() for sc in win._app_shortcuts}
    assert "Ctrl+Alt+S" in keys and "Ctrl+," not in keys and "Ctrl+N" in keys and "Ctrl+8" in keys
    settings.app_keys = {}
    win.apply_app_keys()                                     # (after Settings: made again at once)
    assert "Ctrl+," in {sc.key().toString() for sc in win._app_shortcuts}
    win.close()
    settings.app_keys = {"pdf.undo": ["Ctrl+Alt+Z"]}
    page = PdfToolsPage(settings)
    t = page.show_tool("edit")
    assert "Ctrl+Alt+Z" in _keys_on(t) and "Ctrl+Z" not in _keys_on(t)
    page.close()


# ================================================================== no instructions filling the screens
def test_tools_show_a_keys_and_tips_button_not_instructions(app, settings, monkeypatch):  # noqa: F811
    from udp import app_keys as ak
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    page.resize(1300, 800)
    page.show()
    t = page.show_tool("edit")
    first = t.props.widget(0)
    assert len(first.text()) < 90 and "Tip:" not in first.text()
    assert t.keys_b.text().replace("&&", "&") == "Help"                 # (Phase 88: was "Keys & tips")
    opened = []
    monkeypatch.setattr(ak, "open_keys_and_tips", lambda w, area="": opened.append(area) or True)
    t.keys_b.clicked.disconnect()
    t.keys_b.clicked.connect(lambda: ak.open_keys_and_tips(t.keys_b, "pdf"))
    t.keys_b.click()
    assert opened == ["pdf"]
    assert not t.pages.hint.isVisible()
    scan = page.show_tool("scan")
    assert not scan.keys_b.isVisibleTo(scan)       # (Phase 88: the ? at the top of the page is the one way to help)
    # every button says what it does (a word or a tooltip)
    for key in ("edit", "merge", "split", "compress", "from", "to", "scan", "ocr", "protect", "redact", "compare"):
        tool = page.show_tool(key)
        pump(app, 0.05)
        for b in tool.findChildren(QAbstractButton):
            if b.isVisibleTo(tool) and type(b).__name__ in ("QToolButton", "QPushButton") and \
                    b.parent().objectName() != "qt_tabwidget_tabbar" and not type(b.parent()).__name__ == "QLineEdit":
                assert b.text().strip() or b.toolTip().strip(), (key, b.icon().name())
    page.close()


def test_the_main_window_opens_settings_at_keys_and_tips(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui import main_window as mw
    from udp.gui.bridge import Bridge
    from udp.manager import DownloadManager
    shown = []

    class FakeDialog:
        def __init__(self, s, parent=None):
            pass

        def show_section(self, name, area=""):
            shown.append((name, area))

        def exec(self):
            return 0
    monkeypatch.setattr(mw, "SettingsDialog", FakeDialog)
    db = Database(str(tmp_path / "o.db"))
    win = mw.MainWindow(DownloadManager(settings, db, autostart_loop=False), ConverterQueue(settings, db), Bridge())
    from udp import app_keys as ak
    assert ak.open_keys_and_tips(win, "editor")
    assert shown == [("Help & tips", "editor")]                         # (Phase 88: renamed)
    win.close()


# ================================================================== Find Files: what happens to a download
class _Item:
    def __init__(self, url, status, downloaded=0, size=None, path="", error="", page_url="", created_at=1.0):
        self.url, self.status, self.downloaded, self.size, self.error = url, status, downloaded, size, error
        self.page_url, self.final_url, self.created_at = page_url, "", created_at
        self.id = "id-" + url[-6:] + status
        self.filename = os.path.basename(path) if path else ""
        self.path = path


def _found(url, name="book.pdf"):
    return fd.Found(title="A book", url=url, name=name, ext=".pdf", source="Zenodo", match=1.0, cover=1.0)


def test_download_state_from_the_list_and_the_folder(settings, tmp_path):
    from udp.gui import finder_page as fp
    done_file = tmp_path / "Documents" / "book.pdf"
    done_file.parent.mkdir()
    done_file.write_bytes(b"%PDF")
    settings.download_dir, settings.use_categories = str(tmp_path), True
    f = _found("https://a.org/book.pdf")
    st = lambda items, **k: fp.download_state(f, {i.url: i for i in items}, settings, **k)[0]  # noqa: E731
    assert st([_Item(f.url, "downloading", 450, 1000)]) == "active"
    assert fp._pct(_Item(f.url, "downloading", 450, 1000)) == "45 %"
    assert st([_Item(f.url, "queued")]) == "queued" and st([_Item(f.url, "paused", 1, 4)]) == "paused"
    assert st([_Item(f.url, "failed", error="403")]) == "failed"
    assert st([_Item(f.url, "completed", path=str(done_file))]) == "done"
    assert st([_Item(f.url, "completed", path=str(tmp_path / "moved.pdf"))]) == "gone"
    assert st([], checking={f.url}) == "checking"
    # nothing in the list, but a file with its name where it would go (Documents, as Settings sorts them)
    assert fp.download_state(f, {}, settings) == ("disk", None, str(done_file))
    assert fp.download_state(_found("https://a.org/x.pdf", "other.pdf"), {}, settings)[0] == ""
    assert fp.download_state(f, {}, settings, folder=str(tmp_path / "elsewhere"))[0] == ""
    # an address the file moved to (or a copy elsewhere) counts too
    f.alt = ["https://mirror.org/book.pdf"]
    assert fp.download_state(f, {"https://mirror.org/book.pdf": _Item("x", "downloading")}, settings)[0] == "active"


def _page(settings, m):
    from udp.gui.finder_page import FinderPage
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = False
    p = FinderPage(m, settings)
    p.resize(1400, 760)
    p.show()
    return p


def test_the_page_shows_progress_and_what_you_have(app, settings, tmp_path, monkeypatch):  # noqa: F811
    import threading

    from udp.gui import finder_page as fp
    monkeypatch.setattr(fd, "preview", lambda f, s=None, stop=None: (None, ""))
    settings.download_dir, settings.use_categories = str(tmp_path), False
    have = tmp_path / "have.pdf"
    have.write_bytes(b"%PDF")

    class M:
        def __init__(self):
            self.items, self.lock, self.started = {}, threading.RLock(), []

        def add(self, url, **kw):
            it = _Item(url, "queued", page_url=kw.get("page_url") or "")
            it.id = f"n{len(self.items)}"
            self.items[it.id] = it
            return it

        def start(self, item_id):
            self.started.append(item_id)
    m = M()
    checks = []
    monkeypatch.setattr(fd, "check", lambda f, s=None: (checks.append(f.url), ("ok", "", None,
                                                                               f.url + "?final"))[1])
    p = _page(settings, m)
    res = fd.SearchResult(query="book")
    a, b = _found("https://a.org/new.pdf", "new.pdf"), _found("https://a.org/have.pdf", "have.pdf")
    res.files = [a, b]
    p.res = res
    p._fill()
    assert p.table.item(0, fp.C_STATE).text() == "" and p.table.item(1, fp.C_STATE).text() == "✓ In your folder"
    p.table.setCurrentCell(1, fp.C_TITLE)
    assert p.panel.get_b.text() == "Open" and p.panel.folder_b.isVisible() and p.panel.again_b.isVisible()
    assert "already in" in p.panel.state_l.text() and p.panel.state_l.toolTip() == str(have)
    opened = []
    monkeypatch.setattr(fp, "open_file", lambda parent, path: opened.append(path) or True)
    p.panel.get_b.click()
    assert opened == [str(have)]
    # "Download this" on the new one: Checking… → in the list → Downloading 45 % → Open
    p.table.setCurrentCell(0, fp.C_TITLE)
    assert p.panel.get_b.text() == "Download this"
    p.panel.get_b.click()
    assert wait(app, lambda: m.items, 10)
    it = next(iter(m.items.values()))
    assert it.url == a.url + "?final" and it.page_url == a.url                 # found again by the result
    assert wait(app, lambda: p.table.item(0, fp.C_STATE).text() == "Waiting…", 5)
    assert p.panel.get_b.state == "waiting" and p.panel.prog.isVisible()    # (Phase 141: a click on it pauses)
    assert "Status column" in p.status.text()
    it.status, it.downloaded, it.size = "downloading", 450, 1000
    assert wait(app, lambda: p.table.item(0, fp.C_STATE).text() == "⬇ 45 %", 5)
    assert p.panel.get_b.text() == "Downloading 45 %" and p.panel.get_b.value == 0.45 and p.panel.prog.value() == 450
    f_path = tmp_path / "new.pdf"
    f_path.write_bytes(b"%PDF")
    it.status, it.path, it.filename = "completed", str(f_path), "new.pdf"
    assert wait(app, lambda: p.table.item(0, fp.C_STATE).text() == "✓ Downloaded", 5)
    assert p.panel.get_b.text() == "Saved"                                    # (Phase 141: for 2.2 s, then Open)
    assert wait(app, lambda: p.panel.get_b.text() == "Open", 5)
    assert "Downloaded" in p.panel.state_l.text() and p.panel.state_l.toolTip() == str(f_path)
    assert not p._state_timer.isActive()                          # (nothing busy any more: the timer rests)
    # pressing Download again on a file you have asks first – No: nothing is added
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.exec", lambda self: 65536)          # No
    n = len(m.items)
    p.download([a])
    pump(app, 0.3)
    assert len(m.items) == n
    p.panel.again_b.click()                                       # "Download again": no question, a new copy
    assert wait(app, lambda: len(m.items) == n + 1, 10)
    # a paused one: the button resumes it
    it2 = list(m.items.values())[-1]
    it2.status, it2.downloaded, it2.size = "paused", 1, 4
    p.refresh_states()
    assert p.panel.get_b.text() == "Resume · 25 %"
    p.panel.get_b.click()
    assert m.started == [it2.id]
    p.close()


def test_already_downloading_is_said_not_added_twice(app, settings, tmp_path, monkeypatch):  # noqa: F811
    import threading
    monkeypatch.setattr(fd, "preview", lambda f, s=None, stop=None: (None, ""))
    settings.download_dir = str(tmp_path)
    a = _found("https://a.org/run.pdf", "run.pdf")

    class M:
        items = {"x": _Item(a.url, "downloading", 10, 100)}
        lock = threading.RLock()

        def add(self, *a, **k):
            pytest.fail("added twice")
    p = _page(settings, M())
    res = fd.SearchResult(query="run")
    res.files = [a]
    p.res = res
    p._fill()
    p.download([a])
    assert "Already downloading" in p.status.text()
    p.close()
