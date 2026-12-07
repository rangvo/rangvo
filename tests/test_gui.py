"""GUI smoke test (runs headless with QT_QPA_PLATFORM=offscreen). Saves screenshots when
UDP_SHOTS is set so the look can be reviewed."""
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from udp.converter import ConverterQueue  # noqa: E402
from udp.db import Database  # noqa: E402
from udp.gui import theme  # noqa: E402
from udp.gui.add_dialog import AddDialog  # noqa: E402
from udp.gui.bridge import Bridge, run_in_thread  # noqa: E402
from udp.gui.main_window import MainWindow  # noqa: E402
from udp.gui.settings_dialog import SettingsDialog  # noqa: E402
from udp.manager import DownloadManager  # noqa: E402
from udp.models import DownloadItem, Status  # noqa: E402

from .conftest import Handler  # noqa: E402

SHOTS = os.environ.get("UDP_SHOTS")


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, secs=0.3):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def shot(widget, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        widget.grab().save(str(Path(SHOTS) / f"{name}.png"))


def test_main_window_end_to_end(app, server, settings, tmp_path, sample_video):
    settings.use_gpu = False
    db = Database(tmp_path / "g.db")
    conv = ConverterQueue(settings, db)
    m = DownloadManager(settings, db)
    bridge = Bridge()
    win = MainWindow(m, conv, bridge)
    win.resize(1280, 720)
    win.show()
    # a mix of states
    done = m.add(f"{server}/gui/Ubuntu-24.04-desktop-amd64.iso?size=3000000")
    slow = m.add(f"{server}/gui/Big.Buck.Bunny.1080p.mkv?size=40000000&delay=0.05")
    m.add(f"{server}/status/404")
    q = m.add(f"{server}/gui/setup_tool.exe?size=500000", start_now=False)
    m.pause(q.id)
    m.add_item(DownloadItem(url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", kind="media",
                            filename="Rick Astley - Never Gonna Give You Up.mp4", status="queued",
                            category="Video"), start_now=False)
    m.pause(m.list_items()[-1].id)
    end = time.time() + 20
    while time.time() < end and not (done.status == "completed" and slow.downloaded > 1_000_000):
        pump(app, 0.1)
    pump(app, 1.2)
    model = win.downloads.model
    assert model.rowCount() == 5
    names = [model.data(model.index(r, 0)) for r in range(5)]
    assert "Ubuntu-24.04-desktop-amd64.iso" in names
    from udp.gui.downloads_view import C_STATUS
    statuses = {model.data(model.index(r, C_STATUS)) for r in range(5)}
    assert {"Completed", "Paused"} <= statuses
    assert "Failed – Gone from the website" in statuses           # (Phase 83: why it failed, in a few words)
    shot(win, "1_downloads")

    # status filter chips
    win.downloads.chips["failed"].click()
    pump(app)
    assert model.rowCount() == 1
    win.downloads.chips["all"].click()
    win.downloads.category.setCurrentIndex(win.downloads.category.findData("Video"))
    pump(app)
    assert model.rowCount() == 2
    win.downloads.category.setCurrentIndex(0)
    pump(app)

    # link grabber with a real page
    Handler.pages["/page/gui"] = ('<a href="/gui/files/manual.pdf?size=20000">Manual</a>'
                                  '<a href="/gui/files/driver.zip?size=900000">Driver</a>'
                                  '<video src="/gui/files/intro.mp4?size=300000"></video>')
    win.open_grabber_with(f"{server}/page/gui")
    end = time.time() + 15
    while time.time() < end and win.grabber.table.rowCount() < 3:
        pump(app, 0.1)
    pump(app, 1.5)
    assert win.grabber.table.rowCount() >= 3
    shot(win, "2_grabber")
    assert win.current_page() == "grabber"

    # converter with a queued job
    # clipboard -> Link Grabber (collect mode)
    n0 = len(win.grabber.links)
    assert win.grabber.add_links(__import__("udp.grabber", fromlist=["x"]).links_from_text(
        "https://x.test/a/book.epub https://x.test/b/c.torrent")) == 2
    assert len(win.grabber.links) == n0 + 2

    win.open_converter_with([str(sample_video)])
    assert win.converter_tab.files.count() == 1
    win.converter_tab.op.setCurrentIndex(win.converter_tab.op.findData("extract_audio"))
    win.converter_tab.out.setText(str(tmp_path / "conv_out"))
    win.converter_tab._start()
    assert conv.wait_idle(60)
    pump(app, 1.0)
    win.converter_tab.tick()
    assert win.converter_tab.table.item(0, 2).text() == "Completed"
    win.converter_tab.files.add_files([str(sample_video)])
    win.converter_tab.op.setCurrentIndex(win.converter_tab.op.findData("edit"))
    win.converter_tab.e_text.setText("Tanmoy")
    win.converter_tab.e_crop.setCurrentIndex(win.converter_tab.e_crop.findData("1:1"))
    win.converter_tab._edit_preview()
    end = time.time() + 20
    while time.time() < end and win.converter_tab.e_preview.pixmap().isNull():
        pump(app, 0.1)
    assert not win.converter_tab.e_preview.pixmap().isNull()
    shot(win, "3_video_edit")

    # images page
    from PIL import Image
    img = tmp_path / "holiday.jpg"
    Image.new("RGB", (1600, 1000), (30, 140, 200)).save(img)
    win.open_file_in_app(str(img))
    ip = win.page("images")
    ip.wm_text.setText("© Tanmoy")
    ip.gray.setChecked(True)
    end = time.time() + 10
    while time.time() < end and ip.preview.pixmap().isNull():
        pump(app, 0.1)
    assert not ip.preview.pixmap().isNull()
    ip.fmt.setCurrentIndex(ip.fmt.findData("webp"))
    ip.out.setText(str(tmp_path / "img_out"))
    ip._start()
    end = time.time() + 20
    while time.time() < end and not (ip._batch and ip._batch.status in ("completed", "failed")):
        pump(app, 0.1)
    pump(app, 0.5)
    assert ip._batch.status == "completed" and ip._batch.outputs[0].endswith(".webp")
    shot(win, "4_images")

    # screen recorder page (devices listed on Windows only)
    win.show_page("recorder")
    pump(app, 0.5)
    shot(win, "5_recorder")
    rp = win.page("recorder")
    rp.out.setText(str(tmp_path / "rec"))
    real_options = rp.options

    def fake_options():
        o = real_options()
        o.test_source = ["-re", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30"]
        return o
    rp.options = fake_options
    saved = []
    rp.recording_done.connect(saved.append)
    rp._toggle()                               # 3 s countdown, then records
    end = time.time() + 10
    while time.time() < end and not rp.bar:
        pump(app, 0.1)
    assert rp.bar is not None
    pump(app, 2.0)
    rp.stop()
    end = time.time() + 30
    while time.time() < end and not saved:
        pump(app, 0.1)
    assert saved and saved[0].endswith(".mp4") and os.path.getsize(saved[0]) > 1000
    win.showNormal()

    # player (mpv engine when libmpv is installed)
    win.open_file_in_app(str(sample_video))
    pl = win.page("player")
    end = time.time() + 10
    while time.time() < end and pl.engine.state()["pos"] <= 0.2:
        pump(app, 0.1)
    assert pl.playlist.count() == 1 and pl.engine.state()["pos"] > 0
    if pl.engine.full:
        pl.side.setCurrentIndex(2)                         # Audio: equalizer
        pl.eq_preset.setCurrentIndex(pl.eq_preset.findText("Rock"))
        pl._eq_preset()
        pump(app, 0.3)
        assert "equalizer" in str(pl.engine._get("af", ""))
        shot(win, "6_player_eq")
        pl.side.setCurrentIndex(3)                         # Video: adjustments & effects
        pl.effect_boxes["grayscale"].setChecked(True)
        pl.adjust["contrast"].setValue(25)
        pump(app, 0.3)
        assert "hue=s=0" in str(pl.engine._get("vf", "")) and pl.engine._get("contrast", 0) == 25
        shot(win, "6b_player_video")
        pl.side.setCurrentIndex(1)
        shot(win, "6c_player_tracks")
        snap = pl.snapshot()
        assert snap and os.path.getsize(snap) > 1000
    pl.toggle_minimal()
    pump(app, 0.3)
    assert not win.side_nav.isVisible() and not pl.topbar.isVisible() and pl.controls.isVisible()
    shot(win, "6d_player_minimal")
    win.show_page("downloads")                           # leaving the page restores everything
    assert win.side_nav.isVisible() and not pl.minimal
    win.show_page("player")
    pl.stop()

    # library & reader
    from .test_reader import make_epub, make_pdf
    books = tmp_path / "books"
    books.mkdir()
    make_pdf(books / "Physics Notes.pdf", pages=4)
    make_epub(books / "novel.epub")
    lib = win.page("library")
    win.show_page("library")
    assert lib.add_paths([str(books)]) == 2
    pump(app, 0.5)
    assert lib.views.currentWidget() is lib.home and lib.home.row.count() == 2   # Phase 46: opens on Home
    shot(win, "7_library_home")
    lib.select_shelf("all")
    pump(app, 0.3)
    assert lib.grid.count() == 2
    shot(win, "7_library")
    lib.open_path(str(books / "Physics Notes.pdf"))
    pump(app, 0.5)
    rv = lib.reader
    assert rv.doc and rv.doc.page_count == 4
    rv.theme_box.setCurrentIndex(rv.theme_box.findData("Sepia"))
    rv.mode_box.setCurrentIndex(rv.mode_box.findData("dual"))
    rv.side_b.setChecked(True)
    rv._toggle_side()
    rv.go(2)
    pump(app, 0.6)
    assert rv.page_spin.value() in (3, 4)
    shot(win, "8_reader")
    rv.go(0)
    import pymupdf
    hit = rv.doc.doc[0].search_for("quick brown fox")[0]
    from udp import reader_core as rc
    assert rc.add_text_markup(rv.doc, 0, hit, "highlight") >= 3
    rv._annotated(0)
    assert rv.save_b.isEnabled()
    rv._save()
    assert not rv.dirty
    rv._back()
    pump(app, 0.3)
    assert lib.lib.by_path(str(books / "Physics Notes.pdf")).page == 0

    # add dialog detects kinds
    win.show_page("downloads")
    dlg = AddDialog(m, settings, "https://youtu.be/dQw4w9WgXcQ\nhttps://example.com/a.zip", {}, win)
    dlg.show()
    pump(app, 0.6)
    assert "1 file link" in dlg.detect_label.text() and "1 video" in dlg.detect_label.text()
    dlg.adv_toggle.setChecked(True)
    pump(app)
    shot(dlg, "4b_add_dialog")
    dlg.close()

    sd = SettingsDialog(settings, win)
    sd.show()
    pump(app)
    shot(sd, "9_settings")
    tabs = sd.sections
    tabs.setCurrentIndex([tabs.tabText(i) for i in range(tabs.count())].index("Remote"))
    pump(app)
    shot(sd, "9b_settings_remote")
    tabs.setCurrentIndex([tabs.tabText(i) for i in range(tabs.count())].index("Player"))
    pump(app)
    shot(sd, "9c_settings_player")
    tabs.setCurrentIndex([tabs.tabText(i) for i in range(tabs.count())].index("Help & tips"))   # (Phase 63; 88: renamed)
    pump(app)
    shot(sd, "9d_settings_player_keys")
    sd.close()

    # request from the browser extension (no dialog)
    bridge.add_request.emit({"url": f"{server}/gui/from_browser.bin?size=1234", "ask": False,
                             "referer": "https://site/"})
    end = time.time() + 10
    while time.time() < end and not any(i.url.endswith("from_browser.bin?size=1234") and
                                        i.status == "completed" for i in m.list_items()):
        pump(app, 0.1)
    assert any(i.referer == "https://site/" for i in m.list_items())

    # a light skin, then back
    theme.apply(app, "Paper")
    win.show_page("downloads")
    pump(app, 0.5)
    shot(win, "10_skin_light")
    theme.apply(app, "Dark")

    win.quit_app()
    m.shutdown()
    conv.shutdown()


def test_run_in_thread_delivers_on_gui_thread(app):
    import threading
    got = {}
    main = threading.get_ident()
    run_in_thread(lambda: 42, lambda r: got.update(v=r, t=threading.get_ident()))
    end = time.time() + 3
    while time.time() < end and "v" not in got:
        pump(app, 0.05)
    assert got["v"] == 42 and got["t"] == main
