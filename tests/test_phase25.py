"""Phase 25 – pages in their own windows or as panels, picture-in-picture, the layout remembered."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QDockWidget  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


@pytest.fixture
def make_window(app, settings, tmp_path):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    made = []

    def make():
        db = Database(tmp_path / "w.db")
        m = DownloadManager(settings, db)
        win = MainWindow(m, ConverterQueue(settings, db), Bridge())
        win.show()
        pump(app)
        made.append(win)
        return win
    yield make
    for w in made:
        w.quit_app()
        w.m.shutdown()
    pump(app)


def test_a_page_in_its_own_window_and_back(app, make_window):
    win = make_window()
    lm = win.layouts
    holder = win.pages["downloads"]
    lm.detach("downloads", "window")
    pump(app)
    w = lm.windows["downloads"]
    assert w.isVisible() and holder.window() is w and w.windowTitle().startswith("Downloads")
    assert (w.windowFlags() & Qt.WindowType_Mask) == Qt.Window   # (a real window with its own taskbar button)
    win.show_page("downloads")
    assert win.stack.currentWidget() is lm.placeholders["downloads"] and win.current_page() == "downloads"
    item = win.m.add("https://example.com/x.zip", start_now=False)
    win.downloads.rebuild()
    win._tick()                                                  # (the list keeps updating in its window)
    assert any(r.id == item.id for r in win.downloads.model.rows)
    w.close()                                                    # closing the window brings the page back
    pump(app)
    assert not lm.is_detached("downloads") and holder.window() is win and not w.isVisible()
    assert win.stack.indexOf(holder) >= 0 and win.stack.indexOf(lm.placeholders["downloads"]) < 0
    win.show_page("downloads")
    assert win.stack.currentWidget() is holder


def test_pages_as_panels_snap_stack_and_close(app, make_window):
    win = make_window()
    lm = win.layouts
    lm.detach("grabber", "panel")
    lm.detach("images", "panel")
    pump(app)
    dg, di = lm.docks["grabber"], lm.docks["images"]
    assert isinstance(dg, QDockWidget) and win.dockWidgetArea(dg) == Qt.RightDockWidgetArea
    assert lm.panel_content("grabber") is win.pages["grabber"] and dg.objectName() == "dock_grabber"
    assert win.minimumSizeHint().width() < 1800                  # (a wide page scrolls inside its panel)
    win.tabifyDockWidget(dg, di)                                 # stacked as tabs
    win.addDockWidget(Qt.BottomDockWidgetArea, di)               # snapped somewhere else
    assert win.dockWidgetArea(di) == Qt.BottomDockWidgetArea
    lm.detach("grabber", "window")                               # panel -> window
    pump(app)
    assert lm.windows["grabber"].isVisible() and not dg.isVisible()
    lm.detach("grabber", "panel")                                # and back
    pump(app)
    assert lm.panel_content("grabber") is win.pages["grabber"] and dg.isVisible()
    di.close()                                                   # the panel's close button: back into the window
    pump(app, 0.3)
    assert not lm.is_detached("images") and win.pages["images"].window() is win


def test_player_window_picture_in_picture_and_full_screen(app, make_window):
    win = make_window()
    lm = win.layouts
    pl = win.page("player")
    video = pl.engine.widget
    wid = int(video.winId())
    lm.detach("player", "window")
    pump(app)
    assert int(video.winId()) == wid                             # same native window: the video keeps playing
    lm.set_on_top("player", True)
    assert lm.windows["player"].windowFlags() & Qt.WindowStaysOnTopHint
    lm.set_on_top("player", False)
    # full screen goes to the Player's own window, not the main window
    pl.toggle_fullscreen()
    pump(app)
    assert lm.windows["player"].isFullScreen() and not win.isFullScreen() and win.side_nav.isVisible()
    pl.toggle_fullscreen()
    pump(app)
    assert not lm.windows["player"].isFullScreen()
    lm.attach("player")
    # picture-in-picture from the main window
    win.show_page("player")
    pl.pip_b.click()                                             # the Player's picture-in-picture button
    pump(app)
    w = lm.windows["player"]
    assert lm.in_pip and w.isVisible() and (w.windowFlags() & Qt.WindowStaysOnTopHint)
    assert pl.minimal and not win.headers["player"].isVisible() and w.width() <= 500
    assert int(video.winId()) == wid
    saved = lm.save()
    assert "player" not in saved["detached"] and saved["page"] == "player"   # (PiP itself isn't remembered)
    w.close()                                                    # closing the small window ends PiP
    pump(app)
    assert not lm.in_pip and not lm.is_detached("player") and not pl.minimal and not pl.pip_b.isChecked()
    assert win.current_page() == "player" and win.headers["player"].isVisible()


def test_the_layout_is_remembered(app, make_window, settings):
    win = make_window()
    lm = win.layouts
    lm.detach("player", "window")
    lm.set_on_top("player", True)
    lm.windows["player"].setGeometry(QRect(100, 120, 1010, 700))
    lm.detach("grabber", "panel")
    win.show_page("images")
    pump(app)
    for _ in range(2):          # (27 Dec 2026: twice – in a small window the menu folds, Phase 138, and the smallest size
        win.setGeometry(QRect(40, 50, win.minimumSizeHint().width(), win.minimumSizeHint().height() + 20))    # shrinks)
        pump(app)
    size1 = win.size()
    win.quit_app()
    saved = settings.window_layout
    assert saved["page"] == "images" and saved["detached"]["player"]["mode"] == "window"
    assert saved["detached"]["player"]["on_top"] and saved["detached"]["grabber"] == {"mode": "panel", "on_top": False}
    win2 = make_window()
    lm2 = win2.layouts
    assert lm2.mode == {"player": "window", "grabber": "panel"}
    assert win2.current_page() == "images" and lm2.on_top["player"]
    assert lm2.windows["player"].isVisible() and lm2.panel_content("grabber") is win2.pages["grabber"]
    assert lm2.windows["player"].windowFlags() & Qt.WindowStaysOnTopHint
    assert abs(win2.height() - size1.height()) < 40 and abs(win2.width() - size1.width()) < 40
    from udp.gui.layout import PageWindow, _qba                  # (Qt fits a saved window onto the screen there is)
    probe = PageWindow("x", "x", "play")
    probe.restoreGeometry(_qba(saved["detached"]["player"]["geometry"]))
    g = lm2.windows["player"].geometry()            # (the test screen is only 800 px wide: the width gets fitted)
    assert (g.y(), g.height()) == (probe.y(), probe.height()) == (99, 700)
    settings.remember_layout = False
    win2.quit_app()
    assert settings.window_layout == {}


def test_a_broken_or_strange_saved_layout_never_stops_the_app(app, make_window, settings):
    settings.window_layout = {"geometry": "!!not base64", "state": "eA==", "page": "nope",
                              "detached": {"nope": {"mode": "window"}, "pdf": {"mode": "sideways"}, "images": "x"}}
    win = make_window()
    assert win.layouts.mode == {} and win.current_page() == "downloads"
    lm = win.layouts
    lm.detach("library", "window")
    lm.windows["library"].move(20000, 20000)                     # a screen that isn't there any more
    lm._fit_on_screen()
    scr = QApplication.primaryScreen().availableGeometry()
    assert scr.intersects(lm.windows["library"].frameGeometry())
    lm.detach("images", "panel")
    lm.reset()
    pump(app)
    assert lm.mode == {} and all(win.pages[k].window() is win for k in ("library", "images"))
