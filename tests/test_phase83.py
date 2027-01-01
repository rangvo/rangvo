"""Phase 83 – clear errors: the 20 most common failures in plain words, with a button that helps (udp/explain.py,
udp/gui/fixes.py) – in Downloads, the Converter, PDF Tools, the tray and the status bar."""
import os

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QMessageBox

from udp import explain
from udp.db import Database
from udp.manager import DownloadManager
from udp.models import DownloadItem, Status

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)

# real messages as the app (and the libraries under it) write them
SAMPLES = [
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate", {}, "ssl"),
    ("Cannot connect: [SSL: CERTIFICATE_VERIFY_FAILED] certificate has expired", {}, "ssl"),
    ("Unable to download webpage: ('Unable to connect to proxy', OSError('Tunnel connection failed: 403 "
     "Forbidden')) (caused by ProxyError(...)); Confirm you are on the latest version using yt-dlp -U",
     {"kind": "media"}, "proxy"),
    ("Couldn't download Balanced – base (145 MB) (config.json): 403 Forbidden – check the internet connection and "
     "try again (it continues where it stopped).", {}, "download_failed"),
    ("Windows Defender found a threat and blocked this file: Trojan:Win32/Wacatac", {}, "antivirus"),
    ("[WinError 225] Operation did not complete successfully because the file contains a virus", {}, "antivirus"),
    ("OSError: [Errno 28] No space left on device", {}, "disk_full"),
    ("Not enough disk space (counting the other running downloads)", {}, "disk_full"),
    ("[WinError 112] There is not enough space on the disk", {}, "disk_full"),
    ("Can't write report.pdf – is it open in another program?", {}, "file_in_use"),
    ("[WinError 32] The process cannot access the file because it is being used by another process", {},
     "file_in_use"),
    ("PermissionError: [Errno 13] Permission denied: 'C:\\\\Program Files\\\\x.mp4'", {}, "no_permission"),
    ("[WinError 5] Access is denied: 'C:\\\\Windows\\\\a.zip'", {}, "no_permission"),
    ("[WinError 206] The filename or extension is too long", {}, "path_too_long"),
    ("[WinError 3] The system cannot find the path specified: 'E:\\\\Videos'", {}, "path_too_long"),
    ("MemoryError", {}, "out_of_memory"),
    ("std::bad_alloc", {}, "out_of_memory"),
    ("Unable to allocate 148. MiB for an array with shape (3600, 5400) and data type float64", {}, "out_of_memory"),
    ("FFmpeg not found – run setup.bat again", {}, "ffmpeg_missing"),
    ("Word, Excel and PowerPoint files need Microsoft Office or the free LibreOffice (libreoffice.org)", {},
     "office_missing"),
    ("This video is DRM protected", {"kind": "media"}, "drm"),
    ("The uploader has not made this video available in your country", {"kind": "media"}, "geo_blocked"),
    ("HTTP Error 429: Too Many Requests", {"kind": "media"}, "rate_limited"),
    ("Unsupported URL: https://example.com/page", {"kind": "media"}, "site_changed"),
    ("Unable to extract uploader id; please report this issue", {"kind": "media"}, "site_changed"),
    ("unable to download video data: HTTP Error 403: Forbidden", {"kind": "media"}, "site_changed"),
    ("Sign in to confirm your age. This video may be inappropriate for some users.", {"kind": "media"},
     "login_needed"),
    ("Private video. Sign in if you've been granted access  (Tip: Settings → Video sites → 'Use cookies from "
     "browser', then try again)", {"kind": "media"}, "login_needed"),
    ("HTTP 401: login required", {}, "login_needed"),
    ("HTTP 403: access denied or link expired - try 'Refresh link'", {}, "link_expired"),
    ("HTTP 410: link expired - try 'Refresh link'", {}, "link_expired"),
    ("HTTP 404: file not found", {}, "not_found"),
    ("Video unavailable. This video has been removed by the uploader  (Tip: Settings → Video sites → 'Use cookies "
     "from browser', then try again)", {"kind": "media"}, "not_found"),
    ("deed.pdf is password-protected – enter its password", {}, "password"),
    ("Post-processing: Wrong or missing archive password", {}, "password"),
    ("Can't open scan.pdf – it is damaged or isn't really a PDF file (code=2: cannot open broken document)", {},
     "pdf_damaged"),
    ("FFmpeg failed: [mov,mp4] moov atom not found  clip.mp4: Invalid data found when processing input", {},
     "media_damaged"),
    ("Cannot connect: [Errno 11001] getaddrinfo failed", {}, "offline"),
    ("Failed after 5 retries: connection closed before the range was complete", {}, "offline"),
    ("Cannot connect: ConnectTimeout: timed out", {}, "offline"),
    ("The PDF helper stopped unexpectedly: Fatal Python error", {}, "stopped"),
]
NOT_KNOWN = ["Download incomplete: 2 part(s) missing – press Resume", "Size mismatch: expected 10, got 9",
             # (the app's own clear messages that a broad rule could get wrong)
             "The browser couldn't print this page (it may need a login or block printing)",
             "The provider refused the login (check user name and password)",
             "OpenSubtitles rejected the API key or login.",
             "Google keeps saying “too many requests” – the free limit is reached for now.",
             "Wrong password for this certificate (or it isn't a .pfx / .p12 file)",
             "This PDF is password-protected and already signed – another signature can't be added",
             "Checksum does NOT match – the file may be corrupted or tampered.",
             "The FTP server refused the login: 530 Login incorrect", "This is a playlist – add it through the "
             "Link Grabber to choose the videos", "", "Select a finished job in the queue first."]


@pytest.mark.parametrize("msg,ctx,key", SAMPLES)
def test_the_common_failures_are_recognised(msg, ctx, key):
    h = explain.explain(msg, **ctx)
    assert h is not None and h.key == key, (msg, h and h.key)
    assert h.raw == msg.strip()


def test_messages_already_clear_stay_as_they_are():
    for m in NOT_KNOWN:
        assert explain.explain(m) is None, m
        assert explain.plain(m) == m
    assert explain.short("Size mismatch: expected 10, got 9\nmore") == "Size mismatch: expected 10, got 9"


def test_a_403_is_an_expired_link_except_on_video_sites():
    assert explain.explain("HTTP Error 403: Forbidden").key == "link_expired"
    assert explain.explain("HTTP Error 403: Forbidden", kind="media").key == "site_changed"


def test_exceptions_work_too():
    assert explain.explain(OSError(28, "No space left on device")).key == "disk_full"
    assert explain.explain(MemoryError()).key == "out_of_memory"
    e = PermissionError(13, "Permission denied")
    assert explain.short(e) == "Can't save here"
    assert explain.plain(ValueError("nothing like that")) == "nothing like that"


def test_twenty_cases_each_with_plain_words_and_known_buttons():
    from udp.gui import fixes
    keys = [r.key for r in explain.RULES]
    assert len(keys) == len(set(keys)) >= 20
    assert {k for _m, _c, k in SAMPLES} == set(keys)                      # (every case is tested)
    for r in explain.RULES:
        assert 4 <= len(r.title) <= 24, r.title                            # (fits the Status column)
        assert r.text.endswith(".") and len(r.text) < 400 and "Error" not in r.text
        for action, label in r.actions:
            assert label and (action.startswith(fixes.GLOBAL) or action in fixes.SELF_DONE or action in
                              ("retry", "refresh_link", "choose_folder", "redownload", "open_page")), action
            if action.startswith("open:"):
                assert action[5:].startswith(("ms-settings:", "windowsdefender://", "https://"))


# ------------------------------------------------------------------ Downloads
@pytest.fixture()
def view(app, settings, tmp_path):  # noqa: F811
    from udp.gui.downloads_view import DownloadsView
    m = DownloadManager(settings, Database(tmp_path / "e.db"))
    v = DownloadsView(m)
    yield v
    m.shutdown()


def _failed(m, error, kind="http", **kw):
    it = DownloadItem(url="https://files.example.com/big.iso", kind=kind, filename="big.iso",
                      status=Status.FAILED.value, error=error, page_url="https://example.com/get", **kw)
    m.add_item(it, start_now=False)
    it.status, it.error = Status.FAILED.value, error
    return it


def test_a_failed_download_says_why_and_offers_the_fix(view, monkeypatch, tmp_path):
    from udp.gui import downloads_view as dv
    m = view.m
    it = _failed(m, "OSError: [Errno 28] No space left on device", save_dir=str(tmp_path / "full"))
    view.rebuild() if hasattr(view, "rebuild") else view.model.rebuild()
    row = view.model.rows.index(it)
    assert view.model.data(view.model.index(row, dv.C_STATUS)) == "Failed – Disk full"
    tip = view.model.data(view.model.index(row, dv.C_NAME), Qt.ToolTipRole)
    assert "Disk full" in tip and "another drive" in tip and "Errno" not in tip
    assert "Details: OSError" in dv._error_text(it)
    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: seen.append(
        (box.text(), box.informativeText(), [b.text() for b in box.buttons()], box.detailedText())) or 0)
    view._double_clicked(view.model.index(row, 0))
    title, text, buttons, details = seen[0]
    assert title == "<b>Disk full</b>" and "big.iso" in text and "Errno 28" in details
    assert {"Choose another folder…", "Free up space", "Close"} <= set(buttons)
    assert it.status == "failed"                                       # (not simply started again)


def test_the_menu_has_the_fix_and_what_went_wrong(view, monkeypatch):
    from PySide6.QtWidgets import QMenu
    it = _failed(view.m, "Sign in to confirm you're not a bot", kind="media")
    view.model.rebuild()
    view.table.selectRow(view.model.rows.index(it))
    labels = []

    def look():                                       # (the menu is open: read it and close it)
        from PySide6.QtWidgets import QApplication
        menu = QApplication.activePopupWidget() or next(
            (w for w in QApplication.topLevelWidgets() if isinstance(w, QMenu) and w.isVisible()), None)
        if menu is None:
            QTimer.singleShot(20, look)
            return
        labels.extend(x.text() for x in menu.actions())
        menu.close()
    QTimer.singleShot(20, look)
    view._context_menu(view.table.visualRect(view.model.index(0, 0)).center())
    assert "Use my browser's login…" in labels and "What went wrong…" in labels
    opened = []
    win = view.window()
    monkeypatch.setattr(type(win), "open_settings", lambda self, section="", anchor="": opened.append(section),
                        raising=False)
    from udp.gui import fixes
    assert fixes.run("settings:Video sites", view, {})
    assert opened == ["Video sites"]


def test_an_unknown_error_still_just_tries_again(view):
    it = _failed(view.m, "Size mismatch: expected 10, got 9")
    view.model.rebuild()
    from udp.gui.downloads_view import C_STATUS, status_text
    assert status_text(it) == "Failed"
    started = []
    view.m.start = started.append
    view._double_clicked(view.model.index(view.model.rows.index(it), C_STATUS))
    assert started == [it.id]


def test_choose_another_folder_moves_what_was_downloaded(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "f.db"))
    try:
        old = tmp_path / "full"
        old.mkdir()
        part = old / "big.iso.udpart"
        part.write_bytes(b"x" * 1000)
        it = _failed(m, "OSError: [Errno 28] No space left on device", save_dir=str(old), part_path=str(part),
                     segments=[{"start": 0, "end": 999, "pos": 600}], downloaded=600)
        started = []
        m.start = started.append
        new = tmp_path / "other drive"
        assert m.change_folder(it.id, str(new))
        assert not part.exists() and (new / "big.iso.udpart").read_bytes() == b"x" * 1000
        assert it.save_dir == str(new) and it.part_path == str(new / "big.iso.udpart")
        assert it.downloaded == 600 and it.segments and started == [it.id]       # (carries on – nothing lost)
        tor = _failed(m, "OSError: [Errno 28] No space left on device", kind="torrent")
        assert not m.change_folder(tor.id, str(new))                             # (torrents place their own files)
    finally:
        m.shutdown()


def test_the_window_runs_each_kind_of_fix(app, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QWidget
    from udp.gui import fixes
    opened = []
    monkeypatch.setattr(fixes, "open_uri", lambda u: opened.append(u) or True)
    h = explain.explain("[WinError 112] There is not enough space on the disk")
    w = QWidget()
    assert fixes.available(h, {}) == [("open:ms-settings:storagesense", "Free up space")]   # (no folder here)
    chosen = []
    ctx = {"choose_folder": lambda: chosen.append(1)}
    assert [a for a, _l in fixes.available(h, ctx)] == ["choose_folder", "open:ms-settings:storagesense"]
    monkeypatch.setattr(QMessageBox, "exec", lambda box: next(
        b for b in box.buttons() if b.text() == "Free up space").click() or 0)
    assert fixes.help_box(w, h, ctx) == "open:ms-settings:storagesense" and opened == ["ms-settings:storagesense"]
    monkeypatch.setattr(QMessageBox, "exec", lambda box: box.buttons()[0].click() or 0)
    assert fixes.help_box(w, h, ctx) == "choose_folder" and chosen == [1]
    monkeypatch.setattr(QMessageBox, "exec", lambda box: next(
        b for b in box.buttons() if b.text() == "Close").click() or 0)
    assert fixes.help_box(w, h, ctx) == ""


# ------------------------------------------------------------------ PDF Tools, Converter, status bar
def test_pdf_tools_say_it_plainly_and_try_again(app):  # noqa: F811
    from udp.gui.pdf_page import ResultBar
    bar = ResultBar()
    bar.show()
    again = []
    bar.fail("Can't write report.pdf – is it open in another program?", retry=lambda: again.append(1))
    t = bar.msg.text()
    assert "Open in another program" in t and "report.pdf" in t and "Close it there" in t
    assert bar.fix_b.isVisible() and bar.fix_b.text() == "Try again"
    bar.fix_b.click()
    assert again == [1]
    bar.fail("Pick at least two PDFs to merge.")                         # (a message that is plain already)
    assert bar.msg.text() == "Pick at least two PDFs to merge." and not bar.fix_b.isVisible()
    bar.fail("MemoryError")                                               # (no "again" given: no button)
    assert "Not enough memory" in bar.msg.text() and not bar.fix_b.isVisible()
    bar.done("Saved.", [])
    assert not bar.fix_b.isVisible()


def test_a_tool_that_fails_can_run_again(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import pdf_page as gp
    pg = gp.PdfToolsPage(settings)
    try:
        t = pg.show_tool("merge")
        calls = []

        def work():
            calls.append(1)
            raise OSError(28, "No space left on device")
        t.run(work, lambda r: ("done", []))
        end = 0
        while len(calls) < 1 or t.result.fix_b.isHidden():
            pump(app, 0.05)
            end += 1
            assert end < 100
        assert "Disk full" in t.result.msg.text()
        assert t.result.fix_action == "open:ms-settings:storagesense"     # (no folder to choose here)
        t.result.retry()
        while len(calls) < 2:
            pump(app, 0.05)
        assert len(calls) == 2
    finally:
        pg.close()


def test_the_converter_queue_says_it_plainly(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.converter import ConverterQueue, ConvertJob
    from udp.gui.converter_tab import ConverterTab
    job = ConvertJob([str(tmp_path / "clip.mp4")])
    job.status, job.error = "failed", "FFmpeg not found – run setup.bat again"
    q = ConverterQueue.__new__(ConverterQueue)
    q.list_jobs = lambda: [job]
    q.subscribe = lambda fn: None
    retried = []
    q.retry = retried.append
    tab = ConverterTab(q, settings)
    tab.rebuild()
    r = tab.rows[job.id]
    assert tab.table.item(r, 3).text() == "FFmpeg is missing – double-click for what helps"
    assert "Features & engines" in tab.table.item(r, 2).toolTip() and "Details: FFmpeg not found" in \
        tab.table.item(r, 2).toolTip()
    tab.table.selectRow(r)
    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: seen.append([b.text() for b in box.buttons()]) or 0)
    tab._open(False)
    assert len(seen) == 1 and {"Get FFmpeg…", "Close"} <= set(seen[0])


def test_the_status_bar_and_tray_use_the_plain_words(app, monkeypatch):  # noqa: F811
    import main
    from PySide6.QtWidgets import QMainWindow
    w = QMainWindow()
    w.show()
    try:
        main._tell_window(OSError, OSError(28, "No space left on device"))
        assert w.statusBar().currentMessage().startswith("Disk full – The drive is full")
        main._tell_window(ValueError, ValueError("odd"))
        assert w.statusBar().currentMessage().startswith("Something went wrong (odd)")
    finally:
        w.close()
