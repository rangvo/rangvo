"""Phase 99 – trust and calm fixes: the name Rangvo where Windows shows the app, "Idle", deleted / failed rows,
Find Files' language, drop-down lists, the REC pill, the folded menu in PDF Tools and the Player's video area."""
from __future__ import annotations

import os
import re
import sys

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ------------------------------------------------------------------ 1. the name Windows shows
def test_rangvo_is_the_name_windows_shows():
    from udp import APP_ID, APP_NAME, system
    assert APP_ID == "UniversalDownloaderPro" and APP_NAME == "Rangvo"     # (the ID stays: pins, data folders)
    if sys.platform != "win32":
        assert system.register_app_name(APP_ID, APP_NAME) is False         # (nothing to do off Windows)
    main = _read("main.py")
    assert "system.register_app_name(APP_ID, APP_NAME" in main
    assert "system.unregister_app_name(APP_ID)" in main                    # (the uninstaller removes it again)
    iss = _read("installer/UniversalDownloaderPro.iss")
    assert iss.count('AppUserModelID: "UniversalDownloaderPro"') == 2       # (both shortcuts carry the ID)
    bat = _read("build_exe.bat")
    assert "scripts\\make_version_info.py build\\version_info.txt" in bat and "--version-file build\\version_info.txt" in bat
    for rel in ("udp/dlna.py", "udp/ocr.py", "udp/escl.py", "udp/finder.py", "udp/engine/torrent_engine.py"):
        src = _read(rel)
        assert not re.search(r'(USER-AGENT:|SERVER:|User-Agent"|server_version|user_agent"|return \(f")'
                             r'[^\n]*UniversalDownloaderPro', src), rel


def test_the_exe_file_details_say_rangvo(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import make_version_info as mv
    finally:
        sys.path.pop(0)
    out = tmp_path / "vi.txt"
    assert mv.main(["x", str(out)]) == 0
    src = out.read_text(encoding="utf-8")
    names = dict(VSVersionInfo=lambda **k: k, FixedFileInfo=lambda **k: k, StringFileInfo=lambda *a: a,
                 StringTable=lambda *a: a, StringStruct=lambda *a: a, VarFileInfo=lambda *a: a,
                 VarStruct=lambda *a: a)
    info = eval(src, names)                      # (the form PyInstaller reads)
    strings = dict(info["kids"][0][0][0][1])
    from udp import __version__
    assert strings["ProductName"] == strings["FileDescription"] == "Rangvo"
    assert strings["ProductVersion"] == __version__ and strings["OriginalFilename"] == "Rangvo.exe"
    assert info["ffi"]["filevers"][:3] == tuple(int(x) for x in __version__.split(".")[:3])


# ------------------------------------------------------------------ the main window
@pytest.fixture()
def win(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    db = Database(tmp_path / "f.db")
    m = DownloadManager(settings, db)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    qapp_85.processEvents()
    yield w
    w.close()
    m.shutdown()


def test_idle_when_nothing_downloads_or_waits(qapp_85, win):  # noqa: F811
    from udp.models import DownloadItem
    w = win
    w.m.queue_running = True
    w._update_actions()
    assert w.queue_label.text() == "Idle"
    it = DownloadItem(url="http://127.0.0.1:9/x.bin")
    with w.m.lock:
        w.m.items[it.id] = it                    # (a download waiting for a free slot)
    w._update_actions()
    assert w.queue_label.text() == "Queue: running"
    w.m.queue_running = False
    w._update_actions()
    assert w.queue_label.text() in ("Queue: stopped", f"Queue: waiting for {w.s.scheduler.start_time}")


# ------------------------------------------------------------------ 2. deleted / failed rows
def _bar_pixel(qapp, item, width=150):
    from PySide6.QtCore import QModelIndex, QRect, Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QStyleOptionViewItem
    from udp.gui.downloads_view import ProgressDelegate

    class Index(QModelIndex):
        def data(self, role=Qt.DisplayRole):
            return item if role == Qt.UserRole else item.progress
    d = ProgressDelegate()
    img = QImage(width, 30, QImage.Format_ARGB32)
    img.fill(QColor("#000000"))
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, width, 30)
    p = QPainter(img)
    d.paint(p, opt, Index())
    p.end()
    return d, opt, QColor(img.pixel(14, 15)), img


def test_a_deleted_download_is_grey_and_a_failed_one_red_each_with_its_action(qapp_85, tmp_path):  # noqa: F811
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QColor, QMouseEvent
    from udp.gui import theme
    from udp.gui.downloads_view import row_problem
    from udp.models import DownloadItem
    gone = DownloadItem(url="http://x/a.pdf", filename="a.pdf", save_dir=str(tmp_path), status="completed")
    there = DownloadItem(url="http://x/b.pdf", filename="b.pdf", save_dir=str(tmp_path), status="completed")
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4")
    failed = DownloadItem(url="http://x/c.pdf", status="failed", size=100, downloaded=60)
    assert (row_problem(gone), row_problem(there), row_problem(failed)) == ("deleted", "", "failed")
    ok = QColor(theme.OK)
    _d, _o, c, _i = _bar_pixel(qapp_85, there)
    assert abs(c.green() - ok.green()) < 30 and abs(c.red() - ok.red()) < 30        # (a file that's there: as before)
    d, opt, c, _i = _bar_pixel(qapp_85, gone)
    assert abs(c.red() - c.green()) < 25 and abs(c.green() - c.blue()) < 25          # grey, not green
    _d2, _o2, c, _i = _bar_pixel(qapp_85, failed)
    err = QColor(theme.ERR)
    assert abs(c.red() - err.red()) < 30 and c.red() > c.green()                       # red
    # the icon at the bar's end: a click there is the row's action
    _r, ic = d._rects(opt, "deleted")
    got = []
    d.action.connect(got.append)

    class Index:
        def data(self, role=Qt.DisplayRole):
            return gone if role == Qt.UserRole else 100.0
    ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(ic.center()), QPointF(ic.center()), Qt.LeftButton,
                     Qt.NoButton, Qt.NoModifier)
    assert d.editorEvent(ev, None, opt, Index()) is True and got == [gone]
    assert all(len(t) <= 45 for t in d.TIPS.values())


def test_the_row_icon_opens_the_right_help(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.db import Database
    from udp.gui.downloads_view import DownloadsView
    from udp.manager import DownloadManager
    from udp.models import DownloadItem
    m = DownloadManager(settings, Database(tmp_path / "d.db"))
    try:
        v = DownloadsView(m)
        calls = []
        monkeypatch.setattr(v, "_gone", lambda it: calls.append(("gone", it.id)))
        monkeypatch.setattr(v, "explain_failure", lambda it: calls.append(("why", it.id)) or True)
        gone = DownloadItem(url="http://x/a.pdf", filename="a.pdf", save_dir=str(tmp_path), status="completed")
        failed = DownloadItem(url="http://x/c.pdf", status="failed", error="HTTP Error 404: Not Found")
        v.progress_delegate.action.emit(gone)
        v.progress_delegate.action.emit(failed)
        assert calls == [("gone", gone.id), ("why", failed.id)]
    finally:
        m.shutdown()


# ------------------------------------------------------------------ 3. Find Files' language; drop-down lists
def test_pictures_archives_and_programs_have_no_language(qapp_85, settings):  # noqa: F811
    from udp.gui.finder_page import NO_LANGUAGE, FinderPage
    settings.finder_kind, settings.finder_language = "documents", "Bengali"
    page = FinderPage(object(), settings)
    assert page.lang.isEnabled() and page.lang.currentData() == "Bengali"
    for kind in NO_LANGUAGE:
        page.kind.setCurrentIndex(page.kind.findData(kind))
        assert not page.lang.isEnabled() and page.lang.currentIndex() == 0
        assert page.lang.currentText() == "Any language"
        assert settings.finder_language == "Bengali"              # (kept for texts)
    page.kind.setCurrentIndex(page.kind.findData("ebooks"))
    assert page.lang.isEnabled() and page.lang.currentData() == "Bengali"
    assert len(page.lang.toolTip()) <= 45


def test_every_drop_down_list_opens_below_its_box(qapp_85):  # noqa: F811
    from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox
    from udp.gui import theme
    theme.apply(qapp_85)
    box = QComboBox()
    box.addItems([f"item {i}" for i in range(30)])
    box.setCurrentIndex(25)
    opt = QStyleOptionComboBox()
    box.initStyleOption(opt)
    assert box.style().styleHint(QStyle.SH_ComboBox_Popup, opt, box) == 0       # (a list under the box)
    box.insertSeparator(5)
    box.show()
    qapp_85.processEvents()
    d = box.view().itemDelegate()
    assert d.metaObject().className() == "_ListDelegate"          # (rows in the app's style, not squeezed)
    assert box.view().sizeHintForRow(0) >= 24 and box.view().sizeHintForRow(5) < 12     # (a thin separator)
    box.close()


# ------------------------------------------------------------------ 4. the REC pill
def test_the_rec_pill_starts_bottom_centre_outside_the_area_and_remembers_a_drag(qapp_85, settings,  # noqa: F811
                                                                                   monkeypatch):
    from PySide6.QtCore import QEvent, QPointF, QRect, Qt
    from PySide6.QtGui import QGuiApplication, QMouseEvent
    from udp import config
    from udp.gui.recorder_page import StopBar, capture_hiding_works, hide_from_capture
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    sc = QGuiApplication.primaryScreen().availableGeometry()
    bar = StopBar(settings)
    g = QRect(bar.pos(), bar.sizeHint())
    assert abs(g.center().x() - sc.center().x()) <= 2 and sc.bottom() - g.bottom() <= StopBar.MARGIN + 2
    assert g.top() > sc.top() + sc.height() // 2                   # (never up by the other programs' toolbars)
    bar.close()
    # a recorded area at the bottom: the pill goes outside it
    area = QRect(sc.left() + 100, sc.bottom() - 300, sc.width() - 200, 300)
    bar = StopBar(settings, area)
    assert not QRect(bar.pos(), bar.sizeHint()).intersects(area) and sc.contains(QRect(bar.pos(), bar.sizeHint()))
    # dragged: remembered for next time
    bar.show()
    qapp_85.processEvents()
    start = bar.frameGeometry().topLeft() + bar.label.geometry().center()
    for t, pos, btn in ((QEvent.MouseButtonPress, start, Qt.LeftButton), (QEvent.MouseMove, start - type(start)(150, 120), Qt.LeftButton),
                        (QEvent.MouseButtonRelease, start - type(start)(150, 120), Qt.NoButton)):
        ev = QMouseEvent(t, QPointF(bar.mapFromGlobal(pos)), QPointF(pos), Qt.LeftButton, btn, Qt.NoModifier)
        {QEvent.MouseButtonPress: bar.mousePressEvent, QEvent.MouseMove: bar.mouseMoveEvent,
         QEvent.MouseButtonRelease: bar.mouseReleaseEvent}[t](ev)
    assert settings.rec_pill_pos == [bar.x(), bar.y()]
    moved = bar.pos()
    bar.close()
    again = StopBar(settings)
    assert again.pos() == moved
    again.close()
    if sys.platform != "win32":
        assert not capture_hiding_works() and hide_from_capture(again) is False   # (older / other: nothing changes)
    assert settings.rec_pill_hidden is True                        # (on by default)


def test_the_recorder_offers_the_switch_only_where_it_works(qapp_85, settings, monkeypatch):  # noqa: F811
    from udp.gui import recorder_page as rp
    page = rp.RecorderPage(settings)
    assert page.pill_hidden.isChecked() and page.pill_hidden.isHidden() == (not rp.capture_hiding_works())
    assert len(page.pill_hidden.toolTip()) <= 45


# ------------------------------------------------------------------ 5. the folded menu; the Player's video area
def test_the_menu_folds_in_pdf_tools_before_the_page_shows(qapp_85, win):  # noqa: F811
    w = win
    assert not w._nav_compact and w.side_nav.width() == 210
    seen = []
    real = w.set_nav_compact

    def spy(on):
        seen.append((on, w.stack.currentWidget() is w.pages["pdf"]))
        real(on)
    w.set_nav_compact = spy
    w.show_page("pdf")
    qapp_85.processEvents()
    assert w._nav_compact and w.side_nav.width() == 64 and w.fold_b.isVisible()
    assert seen and seen[0] == (True, False)                    # folded while the old page was still showing
    w.fold_b.click()                                            # open it: remembered for PDF Tools only
    assert not w._nav_compact and w.s.pdf_fold_nav is False and w.s.editor_fold_nav is True
    w.show_page("downloads")
    assert not w._nav_compact and not w.fold_b.isVisible()
    w.show_page("pdf")
    assert not w._nav_compact and w.fold_b.isVisible()
    w.fold_b.click()
    assert w._nav_compact and w.s.pdf_fold_nav is True


def test_the_video_area_paints_black_and_repaints_when_shown(qapp_85, settings):  # noqa: F811
    from PySide6.QtCore import Qt
    from udp.gui.player_page import MpvEngine

    class FakeMPV:
        mpv_version = "mpv 0.0"

        def __init__(self, **kw):
            self.kw = kw

        def register_key_binding(self, *a):
            pass

    class Mod:
        MPV = FakeMPV
        lazy_decoder = None
    e = MpvEngine(Mod, settings)
    assert e.widget.testAttribute(Qt.WA_StyledBackground) and e.widget.autoFillBackground()
    e.repaint_surface()                                         # (headless: only Qt's own repaint – no error)
    src = _read("udp/gui/player_page.py")
    assert "QTimer.singleShot(0, self.engine.repaint_surface)" in src
