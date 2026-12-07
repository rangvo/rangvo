"""Phase 87 – Find anything: one box (Ctrl+Shift+F, or the box at the top of the side bar) for every tool, action
and file. Type "compress", "sign", "subtitles", "make pdf smaller", "mp3" … and go straight there."""
import os
import time

import pytest

from udp import commands


# ------------------------------------------------------------------ the search
@pytest.mark.parametrize("query, first", [
    ("compress", "pdf_compress"), ("make pdf smaller", "pdf_compress"), ("compres", "pdf_compress"),
    ("compression", None), ("sign", "fill_sign"), ("signature", "fill_sign"), ("subtitles", "captions"),
    ("subtitels", None), ("mp3", "mp3"), ("steady", "steady"), ("stabilize", "steady"), ("pdf to word", "pdf_word"),
    ("word to pdf", "to_pdf"), ("merge pdf", "pdf_merge"), ("remove noise", "voice"), ("record", "record"),
    ("password", "protect"), ("youtube", "add_links"), ("download playlist", "playlist"), ("dark mode", "skin"),
    ("renamed folder", "moved"), ("page numbers", "numbers"), ("speed limit", "speed"), ("ocr", "ocr"),
    ("reel", "reel"), ("watermark", "img_watermark"), ("pdf chota", "pdf_compress"),
    ("video chota karna", "compress_video"), ("awaz saaf", "voice"), ("color", "colour"), ("um", "fillers"),
])
def test_what_people_type_finds_the_tool(query, first):
    found = commands.search(query)
    assert found, query
    if first:
        assert found[0].id == first, [c.id for c in found[:4]]


def test_a_word_for_three_tools_shows_all_three():
    ids = [c.id for c in commands.search("compress")]
    assert {"pdf_compress", "compress_video", "img_compress"} <= set(ids[:3])
    assert {"captions", "subs_file", "burn_subs", "player_subs"} <= {c.id for c in commands.search("subtitles")}


def test_nothing_for_what_the_app_doesnt_do_and_recent_comes_first():
    assert commands.search("translate") == [] and commands.search("") == []
    plain = [c.id for c in commands.search("compress")]
    lifted = [c.id for c in commands.search("compress", recent=["img_compress"])]
    assert plain[0] != "img_compress" and lifted[0] == "img_compress"


def test_every_command_is_complete_and_unique():
    ids = [c.id for c in commands.COMMANDS]
    assert len(ids) == len(set(ids)) >= 80
    kinds = {"page", "pdf", "video", "quick", "convert", "preset", "smart", "sound", "images", "settings", "player",
             "action"}
    for c in commands.COMMANDS:
        assert c.title and c.where and c.icon and c.tip, c.id
        assert c.target.partition(":")[0] in kinds, c.id
    assert all(commands.by_id(i) for i in commands.SUGGEST)


def test_every_target_names_something_that_exists():
    """The targets are words in udp/commands.py – each must name a real tool, tab or section."""
    from udp.converter import OPERATIONS, PRESETS
    from udp.gui.pdf_page import TOOLS
    from udp.gui.quick_edit import PURPOSES, STEPS
    from udp.gui.video_editor import SmartDialog
    pdf = {t[0] for t in TOOLS}
    steps = {s[0] for s in STEPS}
    src = open(os.path.join(os.path.dirname(__file__), "..", "udp", "gui", "settings_dialog.py"),
               encoding="utf-8").read()
    for c in commands.COMMANDS:
        kind, _, arg = c.target.partition(":")
        if kind == "pdf":
            assert arg in pdf, c.id
        elif kind == "convert":
            assert arg in OPERATIONS, c.id
        elif kind == "preset":
            assert arg in PRESETS, c.id
        elif kind in ("smart", "sound"):
            assert arg in SmartDialog.TITLES, c.id
        elif kind == "quick":
            assert arg in PURPOSES or arg in steps, c.id
        elif kind == "settings":
            assert f'"{arg}")' in src.replace("&&", "&"), c.id
        elif kind == "images":
            assert arg in ("Format & size", "Edit", "Watermark", "Output"), c.id
        elif kind == "player":
            assert arg in ("Playlist", "Tracks", "Audio", "Video", "Marks", "TV"), c.id
        elif kind == "page":
            assert arg in ("downloads", "grabber", "search", "video", "images", "pdf", "recorder", "player",
                           "library"), c.id


# ------------------------------------------------------------------ the window
@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from udp.gui import theme
    theme.apply(app)
    return app


@pytest.fixture()
def win(qapp, settings, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from udp import config
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui import settings_dialog
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    from udp.models import DownloadItem, Status
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    said = []
    for n in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, n, staticmethod(lambda *a, **k: (said.append(a[2]), QMessageBox.Ok)[1]))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: ""))
    sections = []
    orig = settings_dialog.SettingsDialog.show_section
    monkeypatch.setattr(settings_dialog.SettingsDialog, "show_section",
                        lambda self, name, area="": (sections.append(name), orig(self, name, area))[1])
    monkeypatch.setattr(settings_dialog.SettingsDialog, "exec", lambda self: 0)
    db = Database(tmp_path / "f.db")
    m = DownloadManager(settings, db)
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / "Tax return 2025.pdf").write_bytes(b"%PDF-1.4\n")
    it = DownloadItem(url="https://example.com/tax.pdf", filename="Tax return 2025.pdf", save_dir=str(folder))
    m.add_item(it, start_now=False)
    it.status = Status.COMPLETED.value
    m._persist(it)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    qapp.processEvents()
    w._said, w._sections = said, sections
    yield w
    for tl in qapp.topLevelWidgets():
        if tl is not w and tl.isVisible() and hasattr(tl, "reject"):
            tl.reject()
    w.close()
    m.shutdown()


def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _close_others(app, w):
    for tl in app.topLevelWidgets():
        if tl is not w and tl.isVisible() and hasattr(tl, "reject"):
            tl.reject()


def test_every_command_takes_you_there(qapp, win):
    """Each of the ~90 commands, as Enter would run it: the page, tab, tool or window it names is what shows."""
    w = win
    finds = []
    w.find_anything = lambda text="": finds.append(text)      # ("Find one of your files" opens the same window)
    for c in commands.COMMANDS:
        w._sections.clear()
        w.go(c.target)
        _pump(qapp, 0.05)
        kind, _, arg = c.target.partition(":")
        where = w.current_page()
        if kind == "pdf":
            assert where == "pdf" and w.page("pdf").current_tool() == arg, c.id
        elif kind in ("video", "quick", "convert", "preset", "smart", "sound"):
            vp = w.page("video")
            assert where == "video", c.id
            if kind == "quick" or c.target == "video:quick":
                assert vp.tabs.currentWidget() is vp.quick, c.id
                if kind == "quick" and arg not in ("short", "talk", "youtube", "look"):
                    assert list(vp.quick.steps()) == [arg], c.id
            elif kind in ("convert", "preset") or c.target == "video:convert":
                assert vp.tabs.currentWidget() is vp.converter, c.id
                if kind == "convert":
                    assert vp.converter.op.currentData() == arg, c.id
                if kind == "preset":
                    assert vp.converter.op.currentData() == "convert" and vp.converter.preset.currentData() == arg
            else:
                assert vp.editor_shown(), c.id
        elif kind == "images":
            ip = w.page("images")
            assert where == "images" and ip.tabs.tabText(ip.tabs.currentIndex()).replace("&&", "&") == arg, c.id
        elif kind == "player":
            pl = w.page("player")
            assert where == "player" and pl.side.tabText(pl.side.currentIndex()) == arg, c.id
        elif kind == "settings":
            assert w._sections == [arg], c.id
        elif kind == "page":
            assert where == arg, c.id
        elif c.target == "action:add_links":
            assert w._add_dialog is not None and w._add_dialog.isVisible(), c.id
        elif c.target == "action:moved":
            assert where == "downloads" and w._said, c.id
        elif c.target == "action:files":
            assert finds, c.id
        _close_others(qapp, w)


def test_a_smart_tool_with_nothing_picked_says_what_to_do(qapp, win):
    msg = win.go("smart:captions")
    assert "Add your video" in msg and "captions" in msg.lower()


def test_the_window_type_enter_and_go(qapp, win):
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtTest import QTest
    from udp.gui import find_anything as fa
    w = win
    seen = {}

    def inside():
        dlg = w._find_dialog
        if dlg is None:
            QTimer.singleShot(30, inside)
            return
        seen["empty"] = [dlg.list.item(i).text() for i in range(dlg.list.count())]
        QTest.keyClicks(dlg.box, "compress")
        seen["rows"] = [(dlg.list.item(i).data(fa.ROLE_KIND), dlg.list.item(i).text()) for i in range(dlg.list.count())]
        QTest.keyClick(dlg.box, Qt.Key_Down)                 # (↓ while typing: the second result)
        seen["chosen"] = dlg.list.currentItem().text()
        QTest.keyClick(dlg.box, Qt.Key_Return)
    QTimer.singleShot(50, inside)
    QTest.keyClick(w, Qt.Key_F, Qt.ControlModifier | Qt.ShiftModifier)
    _pump(qapp)
    assert "Try" in seen["empty"] and "Compress a PDF (make it smaller)" in seen["empty"]
    assert seen["rows"][0] == ("head", "Tools & actions") and seen["rows"][1][1] == "Compress a PDF (make it smaller)"
    assert seen["chosen"] == "Compress a video (make it smaller)"
    vp = w.page("video")
    assert w.current_page() == "video" and vp.converter.op.currentData() == "compress"
    assert "Add your files" in w.statusBar().currentMessage()
    assert w.s.find_recent[0] == "compress_video"


def test_files_are_found_too_and_open(qapp, win, monkeypatch):
    from PySide6.QtCore import Qt
    from udp.gui.find_anything import ROLE_KIND, FindAnything
    w = win
    opened = []
    monkeypatch.setattr(w, "open_file_in_app", lambda p, where="": opened.append(p))
    dlg = FindAnything(w, "tax")
    kinds = [(dlg.list.item(i).data(ROLE_KIND), dlg.list.item(i).text()) for i in range(dlg.list.count())]
    assert ("file", "Tax return 2025.pdf") in kinds
    dlg.open_fn = w.open_file_in_app
    row = next(i for i in range(dlg.list.count()) if dlg.list.item(i).data(ROLE_KIND) == "file")
    dlg.list.setCurrentRow(row)
    dlg._open()
    assert opened and opened[0].endswith("Tax return 2025.pdf")
    none = FindAnything(w, "translate")
    assert none.list.count() == 0 and "Nothing found" in none.hint.text()
    # "Find one of your files": the box stays, only files
    only = FindAnything(w, "my files")
    j = next(k for k in range(only.list.count()) if getattr(only.list.item(k).data(Qt.UserRole), "id", "") == "files")
    only._open(only.list.item(j))
    assert only.only_files and only.box.text() == ""
    only.box.setText("tax")
    rows = [only.list.item(k).data(ROLE_KIND) for k in range(only.list.count())]
    assert "file" in rows and "tool" not in rows


def test_the_side_bar_box_opens_it(qapp, win):
    from PySide6.QtCore import QTimer
    w = win
    assert w.side_find.isVisible() and w.side_find.text() == "Find anything…"
    got = []

    def inside():
        if w._find_dialog is None:
            QTimer.singleShot(30, inside)
            return
        got.append(w._find_dialog.windowTitle())
        w._find_dialog.reject()
    QTimer.singleShot(50, inside)
    w.side_find.mousePressEvent(None)
    assert got == ["Find anything"]


def test_the_key_is_listed_and_changeable():
    from udp import app_keys
    row = next(r for r in app_keys.ACTIONS if r[0] == "app.global_search") if hasattr(app_keys, "ACTIONS") else None
    src = open(app_keys.__file__, encoding="utf-8").read()
    assert "Find anything" in src and "Ctrl+Shift+F" in src
    assert row is None or row[4]


def test_downloads_fit_a_laptop_screen_with_many_downloads(qapp, settings, tmp_path):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    from udp.models import DownloadItem, Status
    db = Database(tmp_path / "many.db")
    m = DownloadManager(settings, db)
    for k in range(150):
        it = DownloadItem(url=f"https://example.com/{k}.pdf", filename=f"{k}.pdf", save_dir=str(tmp_path))
        m.add_item(it, start_now=False)
        it.status = Status.COMPLETED.value
        m._persist(it)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.show()
    for _ in range(10):
        qapp.processEvents()
    try:
        assert w.minimumSizeHint().width() <= 1366
    finally:
        w.close()
        m.shutdown()
