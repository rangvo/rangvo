"""Phase 138 – a side menu that gets out of the way, shortcuts you can see, small windows, and smooth motion (the
owner, 26 Dec 2026: "no smooth animations nor the side bar … controllable by shortcuts … smart side panels could be
very user-friendly for small screen users")."""
from __future__ import annotations

import os
import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)
from .test_phase99 import win as plain_win  # noqa: F401  (the main window, 1366 × 768)


@pytest.fixture()
def skin(qapp_85):  # noqa: F811
    """The app's own look (its paddings decide what fits)."""
    from udp.gui import theme
    if theme.SKIN != "Dark" or not qapp_85.styleSheet():     # (once: it takes seconds each time)
        theme.set_skin("Dark")
        theme.apply(qapp_85)


@pytest.fixture()
def win(skin, plain_win):  # noqa: F811
    return plain_win


def _press(qapp, w, key, mod=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    w.activateWindow()
    QTest.keyClick(w, key, mod if mod is not None else Qt.ControlModifier)
    qapp.processEvents()


def _hover(qapp, w, key) -> str:
    """The words Qt really shows when the pointer rests on a menu item."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QApplication, QToolTip
    at = w.nav.visualItemRect(w.nav_items[key]).center()
    QApplication.sendEvent(w.nav.viewport(), QHelpEvent(QEvent.ToolTip, at, w.nav.viewport().mapToGlobal(at)))
    text = QToolTip.text()
    QToolTip.hideText()
    return text


def _wait(qapp, ok, s=3.0):
    end = time.time() + s
    while time.time() < end and not ok():
        qapp.processEvents()
        time.sleep(0.005)
    return ok()


@pytest.fixture()
def moving(monkeypatch):
    """Motion on (tests run without it: a window without a screen has nobody to show it to)."""
    from udp.gui import motion
    monkeypatch.setattr(motion, "FORCE", True)
    monkeypatch.setattr(motion, "_slow", set())
    yield motion


# ------------------------------------------------------------------ 1. hide and show
def test_ctrl_backslash_hides_the_menu_and_brings_it_back(qapp_85, win):  # noqa: F811
    from PySide6.QtCore import Qt
    w = win
    wide = w.stack.width()
    assert w.side_nav.isVisible() and not w.edge.isVisible()
    _press(qapp_85, w, Qt.Key_Backslash)
    assert not w.side_nav.isVisible() and w.s.menu_hidden is True and w.edge.isVisible()
    assert w.stack.width() >= wide + 200                       # the page has the room now
    assert "Ctrl+\\" in w.statusBar().currentMessage()         # … and it says how to get it back
    _press(qapp_85, w, Qt.Key_Backslash)
    assert w.side_nav.isVisible() and w.s.menu_hidden is False and not w.edge.isVisible()
    assert w.stack.width() == wide


def test_the_button_at_the_foot_hides_it_too(qapp_85, win):  # noqa: F811
    w = win
    assert w.hide_b.isVisible() and "Ctrl+\\" in w.hide_b.toolTip() and len(w.hide_b.toolTip()) <= 45
    w.hide_b.click()
    qapp_85.processEvents()
    assert not w.side_nav.isVisible() and w.s.menu_hidden


def test_the_pages_open_by_shortcut_while_the_menu_is_hidden(qapp_85, win):  # noqa: F811
    from PySide6.QtCore import Qt
    w = win
    w.set_menu_hidden(True)
    _press(qapp_85, w, Qt.Key_5)                                 # (Phase 141: the keys go down the menu in order)
    assert w.current_page() == "images" and not w.side_nav.isVisible()
    w.show_page("pdf")                                          # (a page that folds the menu: it stays away)
    qapp_85.processEvents()
    assert not w.side_nav.isVisible() and not w._nav_compact
    w.set_menu_hidden(False)
    qapp_85.processEvents()
    assert w.side_nav.isVisible() and w._nav_compact and w.side_nav.width() == 64


def test_a_hidden_menu_is_still_hidden_after_a_restart(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    settings.menu_hidden = True
    db = Database(tmp_path / "r.db")
    m = DownloadManager(settings, db)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    qapp_85.processEvents()
    try:
        assert not w.side_nav.isVisible() and w.edge.isVisible()
    finally:
        w.close()
        m.shutdown()


# ------------------------------------------------------------------ 2. the menu slides in from the edge
def test_pointing_at_the_edge_slides_the_menu_over_the_page(qapp_85, win):  # noqa: F811
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    w = win
    w.set_menu_hidden(True)
    qapp_85.processEvents()
    wide, x = w.stack.width(), w.stack.mapTo(w, QPoint(0, 0)).x()
    QApplication.sendEvent(w.edge, QEvent(QEvent.Enter))
    assert not w.side_nav.isVisible()                           # not for a pointer that only passes by
    assert _wait(qapp_85, lambda: w.side_nav.isVisible())
    assert w.stack.width() == wide and w.stack.mapTo(w, QPoint(0, 0)).x() == x       # the page doesn't move
    assert w.side_nav.width() == 210 and w.side_nav.x() == 0 and w.s.menu_hidden     # shown, not put back
    r = w.nav.visualItemRect(w.nav_items["images"])
    QTest.mouseClick(w.nav.viewport(), Qt.LeftButton, Qt.NoModifier, r.center())
    qapp_85.processEvents()
    assert w.current_page() == "images"
    assert _wait(qapp_85, lambda: not w.side_nav.isVisible())   # a page chosen: it goes away again


def test_it_goes_away_when_the_pointer_leaves(qapp_85, win, monkeypatch):  # noqa: F811
    from PySide6.QtCore import QPoint
    w = win
    w.set_menu_hidden(True)
    where = {"p": QPoint(50, 200)}
    monkeypatch.setattr(w.edge, "pointer", lambda: where["p"])
    w.edge.open()
    qapp_85.processEvents()
    assert w.side_nav.isVisible()
    end = time.time() + 1.0
    while time.time() < end:
        qapp_85.processEvents()
        time.sleep(0.01)
    assert w.side_nav.isVisible()                               # (the pointer rests on it)
    where["p"] = QPoint(700, 300)
    assert _wait(qapp_85, lambda: not w.side_nav.isVisible())


def test_the_shortcut_while_it_is_slid_in_keeps_it(qapp_85, win):  # noqa: F811
    from PySide6.QtCore import Qt
    w = win
    w.set_menu_hidden(True)
    w.edge.open()
    qapp_85.processEvents()
    _press(qapp_85, w, Qt.Key_Backslash)
    assert w.side_nav.isVisible() and not w.s.menu_hidden and not w.edge.isVisible()
    assert w.stack.x() + w.stack.parentWidget().x() >= 210      # beside the page again, not over it


def test_full_screen_views_leave_a_hidden_menu_hidden(qapp_85, win):  # noqa: F811
    w = win
    w.set_menu_hidden(True)
    w._reader_focus(True)
    assert not w.side_nav.isVisible() and not w.edge.isVisible()     # (focus: nothing at the edge either)
    w._reader_focus(False)
    assert not w.side_nav.isVisible() and w.edge.isVisible()
    w.set_menu_hidden(False)
    w._reader_focus(True)
    assert not w.side_nav.isVisible()
    w._reader_focus(False)
    assert w.side_nav.isVisible()


def test_reset_the_whole_layout_brings_the_menu_back(qapp_85, win):  # noqa: F811
    w = win
    w.set_menu_hidden(True)
    w.layouts.reset()
    qapp_85.processEvents()
    assert w.side_nav.isVisible() and not w.s.menu_hidden


def test_the_window_menu_has_it(qapp_85, win):  # noqa: F811
    from PySide6.QtWidgets import QMenu
    w = win
    m = QMenu()
    w._fill_layout_menu(m, "downloads")
    a = next(a for a in m.actions() if a.text().startswith("Show the side menu"))
    assert a.isCheckable() and a.isChecked() and "Ctrl+\\" in a.text()
    a.trigger()
    assert w.s.menu_hidden and not w.side_nav.isVisible()


# ------------------------------------------------------------------ 3. shortcuts you can see
def test_the_menu_shows_each_pages_shortcut(qapp_85, win):  # noqa: F811
    from udp.gui.side_menu import KEY_ROLE
    w = win
    got = {k: it.data(KEY_ROLE) for k, it in w.nav_items.items()}
    assert got["downloads"] == "Ctrl+1" and got["grabber"] == "Ctrl+2" and got["search"] == "Ctrl+3"   # (Phase 141: in order)
    assert got["video"] == "Ctrl+4" and got["library"] == "Ctrl+9"
    for it in w.nav_items.values():                              # the name itself stays as it was
        assert "Ctrl" not in it.text()


def test_the_shortcut_is_really_drawn(qapp_85, win):  # noqa: F811
    from udp.gui.side_menu import KEY_ROLE
    w = win
    w.show_page("images")
    qapp_85.processEvents()
    it = w.nav_items["player"]
    r = w.nav.visualItemRect(it)
    right = r.adjusted(r.width() - 60, 4, -4, -4)

    def inks():
        img = w.nav.viewport().grab(right).toImage()
        return len({img.pixel(x, y) for x in range(img.width()) for y in range(img.height())})
    assert inks() > 4
    it.setData(KEY_ROLE, "")
    qapp_85.processEvents()
    assert inks() == 1


def test_a_changed_shortcut_shows_at_once_and_folded_icons_name_it(qapp_85, win):  # noqa: F811
    from udp.gui.side_menu import KEY_ROLE
    w = win
    w.s.app_keys = {"app.page4": ["Ctrl+Alt+I"]}
    w.apply_app_keys()
    assert w.nav_items["images"].data(KEY_ROLE) == "Ctrl+Alt+I"
    w.show_page("pdf")
    tips = {k: _hover(qapp_85, w, k) for k in ("images", "downloads")}
    assert w._nav_compact and tips == {"images": "Images (Ctrl+Alt+I)", "downloads": "Downloads (Ctrl+1)"}
    assert all(len(w.nav.itemDelegate().tip(w.nav.indexFromItem(it))) <= 45 for it in w.nav_items.values())


def test_the_new_key_is_listed_and_clashes_with_nothing():
    from udp import app_keys as ak
    assert ak.DEFAULTS["app.menu"] == ["Ctrl+\\"] and "app.menu" in ak.CHANGEABLE
    assert [a for a, k in ak.DEFAULTS.items() if "Ctrl+\\" in k] == ["app.menu"]


# ------------------------------------------------------------------ 4. small windows
def test_a_small_window_folds_the_menu_by_itself(qapp_85, win):  # noqa: F811
    w = win
    assert not w._nav_compact
    w.resize(1120, 700)
    qapp_85.processEvents()
    assert w._nav_compact and w.side_nav.width() == 64 and w.fold_b.isVisible()
    w.fold_b.click()                                             # wanted open all the same: remembered
    qapp_85.processEvents()
    assert not w._nav_compact and w.s.small_fold_nav is False
    w.s.small_fold_nav = True
    w.resize(1366, 768)
    qapp_85.processEvents()
    assert not w._nav_compact and not w.fold_b.isVisible()       # room again: as before


def test_nothing_in_the_status_bar_touches_the_edge(qapp_85, win):  # noqa: F811
    from PySide6.QtCore import QPoint
    w = win
    w.rule_label.setText("📱 remote on")
    for page in ("images", "library", "downloads"):
        w.show_page(page)
        w._status_for_page(page, 0)
        qapp_85.processEvents()
        last = max(x.mapTo(w, QPoint(0, 0)).x() + x.width()
                   for x in (w.rule_label, w.limit_combo) if x.isVisible())
        assert w.width() - last >= 8, page


# ------------------------------------------------------------------ 5. motion
def test_motion_follows_windows_and_is_off_without_a_screen(qapp_85, monkeypatch):  # noqa: F811
    from udp.gui import motion
    assert motion.FORCE is None and motion.allowed() is False          # (offscreen: the tests)
    monkeypatch.setattr(motion, "_offscreen", lambda: False)
    monkeypatch.setattr(motion, "_windows_wants_it", lambda: False)     # Settings → Accessibility → Animation effects
    assert motion.allowed() is False
    monkeypatch.setattr(motion, "_windows_wants_it", lambda: True)
    assert motion.allowed() is True
    monkeypatch.setenv("UDP_NO_MOTION", "1")
    assert motion.allowed() is False


def test_a_page_change_fades_and_never_keeps_the_click_waiting(qapp_85, win, moving):  # noqa: F811
    from PySide6.QtCore import Qt
    w = win
    w.show_page("images")
    pic = moving.current(w.stack)
    assert pic is not None and pic.isVisible() and pic.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert w.stack.currentWidget() is w.pages["images"]                 # the new page is there already
    w.show_page("downloads")                                            # another page at once: one picture, not two
    assert len(w.stack.findChildren(moving.Picture)) <= 1 or not pic.isVisible()
    assert _wait(qapp_85, lambda: moving.current(w.stack) is None, 1.0)
    w.show_page("downloads")                                            # the page already shown: nothing moves
    assert moving.current(w.stack) is None


def test_the_player_is_never_covered_by_a_picture(qapp_85, win, moving, monkeypatch):  # noqa: F811
    w = win
    monkeypatch.setattr(moving, "has_native", lambda x: x is w.stack)   # (mpv draws into a window of its own)
    w.show_page("images")
    assert moving.current(w.stack) is None and w.current_page() == "images"


def test_a_page_slow_to_photograph_is_left_out(qapp_85, win, moving, monkeypatch):  # noqa: F811
    w = win
    real, n = moving._grab, []

    def slow(x):
        n.append(1)
        time.sleep(0.06)
        return real(x)
    monkeypatch.setattr(moving, "_grab", slow)
    w.show_page("images")
    w.show_page("downloads")
    w.show_page("images")                                               # (from Downloads for the second time)
    assert len(n) == 2 and w.current_page() == "images"


def test_the_menu_folds_with_a_slide_but_is_there_at_once(qapp_85, win, moving):  # noqa: F811
    w = win
    w.show_page("pdf")
    assert w._nav_compact and w.side_nav.width() == 64                  # the real menu: at once, as always
    assert moving.current(w.centralWidget()) is not None
    assert _wait(qapp_85, lambda: moving.current(w.centralWidget()) is None, 1.0)
    w.set_menu_hidden(True)
    assert not w.side_nav.isVisible()
    assert _wait(qapp_85, lambda: moving.current(w.centralWidget()) is None, 1.0)
    w.edge.open()
    qapp_85.processEvents()
    assert w.side_nav.isVisible() and w.side_nav.x() < 0                # sliding in …
    assert _wait(qapp_85, lambda: w.side_nav.x() == 0, 1.0)


def test_the_mark_glides_to_the_page_chosen(qapp_85, win, moving):  # noqa: F811
    w = win
    _wait(qapp_85, lambda: False, 0.3)
    y0 = w.nav_mark.y()
    w.show_page("images")
    assert w.nav_mark.goal().y() > y0
    seen = set()
    end = time.time() + 1.0
    while time.time() < end and w.nav_mark.geometry() != w.nav_mark.goal():
        qapp_85.processEvents()
        seen.add(w.nav_mark.y())
        time.sleep(0.004)
    assert w.nav_mark.geometry() == w.nav_mark.goal() and len(seen) > 2
    r = w.nav.visualItemRect(w.nav_items["images"])
    assert r.top() <= w.nav_mark.y() and w.nav_mark.geometry().bottom() <= r.bottom()


def test_closing_the_window_in_the_middle_of_a_motion_is_safe(qapp_85, win, moving):  # noqa: F811
    w = win
    w.show_page("images")
    w.set_menu_hidden(True)
    w.edge.open()
    w.close()
    for _ in range(40):
        qapp_85.processEvents()
        time.sleep(0.01)
    assert os.getpid()                                                  # (still here)


# ------------------------------------------------------------------ 6. seen when it was drawn (27 Dec)
def test_every_shortcut_has_room_and_the_foot_keeps_its_words(qapp_85, win):  # noqa: F811
    from udp.gui.side_menu import KEY_ROLE, key_fits
    w = win
    for it in w.nav_items.values():
        if it.data(KEY_ROLE):
            assert key_fits(w.nav.fontMetrics(), it.text(), it.data(KEY_ROLE), w.nav.visualItemRect(it).width()), it.text()
    for b in w.foot_buttons:                                             # ("S…s" and "A…t")
        assert b.width() >= b.iconSize().width() + 4 + b.fontMetrics().horizontalAdvance(b.text()), b.text()
    assert w.hide_b.parentWidget() is not w.foot_buttons[0].parentWidget()


def test_the_page_before_fades_where_it_stood(qapp_85, win, moving):  # noqa: F811
    from PySide6.QtCore import QPoint
    w = win
    w.show_page("images")
    _wait(qapp_85, lambda: moving.current(w.stack) is None, 1.0)
    x0 = w.stack.mapTo(w, QPoint(0, 0)).x()
    w.show_page("pdf")                                                   # (folds the menu: the page starts further left)
    pic = moving.current(w.stack)
    assert w.stack.mapTo(w, QPoint(0, 0)).x() == x0 - 146
    assert pic is not None and pic.mapTo(w, QPoint(0, 0)).x() == x0


def test_a_short_window_shows_every_icon_without_a_scroll_bar(qapp_85, win):  # noqa: F811
    w = win
    for _ in range(2):                                                   # 1366 × 768 at 125 % (first it folds)
        w.resize(1093, 614)
        _wait(qapp_85, lambda: False, 0.05)
    assert w._nav_compact and w.width() <= 1093
    _wait(qapp_85, lambda: False, 0.1)
    assert not w.nav.verticalScrollBar().isVisible()
    last = w.nav.visualItemRect(w.nav_items["library"])
    assert last.bottom() <= w.nav.viewport().height() and last.height() >= 28
    w.resize(1366, 768)
    qapp_85.processEvents()
    assert w.nav.visualItemRect(w.nav_items["library"]).height() > last.height()


# ------------------------------------------------------------------ 7. every page fits a small laptop
PAGES = tuple(p for p, _a, _l in __import__("udp.app_keys", fromlist=["x"]).PAGES)      # (31 Dec 2026: all this copy has)


def test_every_page_fits_1366_by_768_and_the_same_at_125_percent(qapp_85, win):  # noqa: F811
    """Images needed 1500 × 750 and the Link Grabber 1328: on a small laptop the window went off the screen."""
    w = win
    big = {}
    for key in PAGES:
        w.resize(1366, 689)                                              # (768 less the task bar and the title)
        w.show_page(key)
        _wait(qapp_85, lambda: False, 0.05)
        w.resize(1366, 689)
        _wait(qapp_85, lambda: False, 0.05)
        big[key] = (w.width(), w.height())
    assert {k: v for k, v in big.items() if v[0] > 1366 or v[1] > 689} == {}
    small = {}
    w.resize(1093, 650)                                                  # (the menu folds)
    _wait(qapp_85, lambda: False, 0.05)
    for key in PAGES:
        w.resize(1093, 650)
        w.show_page(key)
        _wait(qapp_85, lambda: False, 0.05)
        w.resize(1093, 650)
        _wait(qapp_85, lambda: False, 0.05)
        small[key] = w.width()
    assert {k: v for k, v in small.items() if v > 1093} == {}


def test_the_link_grabbers_row_becomes_icons_when_narrow(qapp_85, win):  # noqa: F811
    w = win
    g = w.grabber
    w.show_page("grabber")
    w.resize(1500, 800)
    qapp_85.processEvents()
    assert g.page_pdf.text() == "Save this page as PDF"
    w.resize(1093, 650)
    qapp_85.processEvents()
    assert g.page_pdf.text() == "" and g.page_pdf.toolTip() == "Save the page as PDF"
    right = g.grab_btn.mapTo(g, g.grab_btn.rect().topRight()).x()
    assert right <= g.width() and g.grab_btn.text() == "Grab"            # nothing pushed out; the main button in words
    assert g.check_btn.mapTo(g, g.check_btn.rect().topRight()).x() <= g.width()
    for b in g._narrow_btns:
        assert b.toolTip(), b
    w.resize(1500, 800)
    qapp_85.processEvents()
    assert g.page_pdf.text() == "Save this page as PDF"


def test_the_first_window_is_never_larger_than_the_screen():
    from PySide6.QtCore import QSize
    from udp.gui.main_window import MainWindow
    assert MainWindow.first_size(QSize(1920, 1032)) == (1320, 820)
    assert MainWindow.first_size(QSize(1093, 574)) == (1073, 524)
    assert MainWindow.first_size(QSize(1366, 720)) == (1320, 670)


def test_the_images_edit_tab_still_reads_every_slider(qapp_85, win):  # noqa: F811
    w = win
    w.show_page("images")
    p = w.page_widgets["images"]
    for n, (_k, s) in enumerate(p.adj.items()):
        s.setValue(1.1 + n / 10)
    o = p.options()
    assert [round(x, 1) for x in (o.brightness, o.contrast, o.saturation, o.sharpness)] == [1.1, 1.2, 1.3, 1.4]


def test_a_video_window_is_found_only_where_it_is_shown(qapp_85):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget
    from udp.gui import motion
    st = QStackedWidget()
    plain, page = QWidget(), QWidget()
    video = QWidget()
    video.setAttribute(Qt.WA_NativeWindow)
    video.setAttribute(Qt.WA_DontCreateNativeAncestors)
    QVBoxLayout(page).addWidget(video)
    st.addWidget(plain)
    st.addWidget(page)
    st.show()
    qapp_85.processEvents()
    assert motion.has_native(st) is False
    st.setCurrentWidget(page)
    qapp_85.processEvents()
    assert motion.has_native(st) is True
    st.close()
