"""Phase 141 – the new look: neutral Clean and Dark, pure grey around pictures, one press movement, the download button with
the real progress, the mark on the place being worked on, empty pages, and four small fixes (row hover, shortcuts in the
menu's order, round filter buttons, whole sizes). What is measured here is written to look_report.txt."""
from __future__ import annotations

import os
import re
import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)
from .test_phase99 import win as plain_win  # noqa: F401  (the main window, 1366 × 768)
from .test_phase140 import LIMIT_MS, clock  # noqa: F401  (how long the window didn't answer)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = os.path.join(os.path.dirname(ROOT), "look_report.txt")
SKINS = ("Clean", "Dark", "Paper")
_lines: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def report():
    _lines.clear()
    yield
    try:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"Rangvo Phase 141 – measured {time.strftime('%d-%m-%Y %H:%M')}\n\n" + "\n".join(_lines) + "\n")
    except OSError:
        pass


@pytest.fixture()
def moving():
    from udp.gui import motion
    was, motion.FORCE = motion.FORCE, True
    yield
    motion.FORCE = was


@pytest.fixture()
def win(qapp_85, plain_win):  # noqa: F811
    from udp.gui import theme
    yield plain_win
    if theme.SKIN != "Clean":
        theme.apply(qapp_85, "Clean")


def pump(app, s=0.05):
    end = time.time() + s
    while time.time() < end:
        app.processEvents()
        time.sleep(0.004)


def lum(c) -> float:
    from PySide6.QtGui import QColor
    c = QColor(c)

    def f(x):
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c.redF()) + 0.7152 * f(c.greenF()) + 0.0722 * f(c.blueF())


def contrast(a, b) -> float:
    x, y = sorted((lum(a), lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


# ------------------------------------------------------------------ colours
TEXTS = [("TEXT", "BG"), ("TEXT", "PANEL"), ("TEXT", "PANEL_2"), ("MUTED", "BG"), ("MUTED", "PANEL"), ("MUTED", "PANEL_2"),
         ("ON_ACCENT", "ACCENT"), ("ON_ACCENT", "ACCENT_2"), ("SEL_TEXT", "SELECT"), ("SEL_TEXT", "SELECT_2"),
         ("NAV_TEXT", "NAV_BG"), ("NAV_MUTED", "NAV_BG"), ("NAV_SEL_TEXT", "NAV_SELECT"), ("TEXT", "BAR"),
         ("OK", "PANEL"), ("WARN", "PANEL"), ("ERR", "PANEL"), ("TEXT", "MEDIA_BG"), ("MUTED", "MEDIA_BG"),
         ("TEXT", "MEDIA_PANEL"), ("MUTED", "MEDIA_PANEL"), ("ACCENT", "PANEL"), ("ACCENT", "BG")]


@pytest.mark.parametrize("skin", SKINS)
def test_every_text_can_be_read(skin):
    from udp.gui import theme
    was = theme.SKIN
    try:
        theme.set_skin(skin)
        got = {f"{a} on {b}": contrast(getattr(theme, a), getattr(theme, b)) for a, b in TEXTS}
        low = min(got, key=got.get)
        _lines.append(f"{skin}: lowest contrast of {len(got)} pairs of text and ground {got[low]:.2f} : 1 ({low}); needed 4.5")
        assert not {k: round(v, 2) for k, v in got.items() if v < 4.5}
        assert contrast(theme.INDICATOR, theme.PANEL_2) >= 3                    # an empty tick box
        assert contrast(theme.MARK, "#ffffff") >= 3                             # marks on a white page
        for k in ("OK", "WARN", "ERR"):                                         # the round button on a chosen row
            assert contrast(getattr(theme, k), theme.SELECT_2) >= 3, k
    finally:
        theme.set_skin(was)


def test_clean_and_dark_are_neutral_and_picture_rooms_pure_grey():
    from PySide6.QtGui import QColor

    from udp.gui import theme
    for skin, pal in theme.SKINS.items():
        for k, v in pal.items():
            if not v.startswith("#"):
                continue
            r, g, b = QColor(v).getRgb()[:3]
            if k.startswith("MEDIA"):
                assert r == g == b, (skin, k, v)
            elif skin != "Paper" and k not in ("OK", "WARN", "ERR", "MARK"):
                assert max(r, g, b) - min(r, g, b) <= 3, (skin, k, v)
    assert len(theme.SKINS) == 3 and theme.SKINS["Paper"]["ACCENT"] == "#a8502f"
    assert not re.search("4f46e5|6366f1", " ".join(" ".join(p.values()) for p in theme.SKINS.values()), re.I)


def test_no_white_icon_on_a_white_button(qapp_85):  # noqa: F811
    from udp.gui import theme
    gui = os.path.join(ROOT, "udp", "gui")
    for name in sorted(os.listdir(gui)):
        if name.endswith(".py"):
            with open(os.path.join(gui, name), encoding="utf-8") as f:
                bad = [ln for ln in f if re.search(r"theme\.icon\(.*[\"']#f{3}(f{3})?[\"']", ln)]
            assert not bad, (name, bad)
    was = theme.SKIN
    try:
        for skin in SKINS:
            theme.set_skin(skin)
            im = theme.icon("download", "ON_ACCENT").pixmap(32, 32).toImage()
            seen = [im.pixelColor(x, y) for x in range(im.width()) for y in range(im.height())
                    if im.pixelColor(x, y).alpha() > 240]
            assert seen and min(contrast(c.name(), theme.ACCENT) for c in seen) >= 4.5, skin
    finally:
        theme.set_skin(was)


def test_around_videos_and_photos_it_is_pure_grey_on_screen(qapp_85, win):  # noqa: F811
    from udp.gui import theme
    from udp.gui.photo_enhance_page import CompareView
    for skin in SKINS:
        theme.apply(qapp_85, skin)
        win.show_page("video")
        win.page("video").show_editor()
        pump(qapp_85, 0.2)
        box = win.page("video").editor_box
        im = box.grab().toImage()
        ed = win.page("video")._editor
        mon = ed.monitor
        at = mon.mapTo(box, mon.rect().bottomLeft())
        spots = [(at.x() + 4, at.y() + 6), (box.width() - 3, box.height() // 3), (2, 8), (box.width() // 2, 3)]
        for x, y in spots:
            k = im.devicePixelRatio()
            c = im.pixelColor(min(max(0, int(x * k)), im.width() - 1), min(max(0, int(y * k)), im.height() - 1))
            assert c.red() == c.green() == c.blue(), (skin, x, y, c.name())
        v = CompareView()
        v.resize(200, 120)
        c = v.grab().toImage().pixelColor(3, 3)
        assert c.red() == c.green() == c.blue(), (skin, c.name())
        v.deleteLater()


# ------------------------------------------------------------------ the press
def test_a_pressed_button_shrinks_and_comes_back(qapp_85, moving):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMenu, QPushButton, QToolButton, QVBoxLayout, QWidget

    from udp.gui import press, ready, theme
    theme.apply(qapp_85)
    w = QWidget()
    lay = QVBoxLayout(w)
    main, tool, menu, off = QPushButton("Save", objectName="primary"), QToolButton(text="Edit"), QPushButton("More"), QPushButton("Later")
    menu.setMenu(QMenu(menu))
    for b in (main, tool, menu, off):
        lay.addWidget(b)
    ready.needs(off, lambda: False, "Open a file first")
    got = []
    main.clicked.connect(lambda: got.append(1))
    w.show()
    pump(qapp_85)
    full = _ink_width(main)
    for b in (main, tool):
        QTest.mousePress(b, Qt.LeftButton)
        assert isinstance(b.graphicsEffect(), press._Smaller)                   # (at once, with the press itself)
        pump(qapp_85, 0.2)
        assert abs(b.graphicsEffect().k - 0.97) < 0.001
        if b is main:
            small = _ink_width(main)
            assert 0.955 <= small / full <= 0.985, (small, full)
        QTest.mouseRelease(b, Qt.LeftButton)
        pump(qapp_85, 0.3)
        assert b.graphicsEffect() is None
    assert got == [1]
    was = off.graphicsEffect()
    QTest.mousePress(off, Qt.LeftButton)
    assert off.graphicsEffect() is was                                          # (not ready yet: it stays as it is)
    QTest.mouseRelease(off, Qt.LeftButton)
    w.close()


def _ink_width(b) -> int:
    from PySide6.QtGui import QColor

    from udp.gui import theme
    im = b.window().grab(b.geometry()).toImage()
    y = im.height() // 2
    want = QColor(theme.ACCENT_2 if b.isDown() else theme.ACCENT)
    xs = [x for x in range(im.width()) if abs(im.pixelColor(x, y).red() - want.red()) < 25]
    return xs[-1] - xs[0] + 1


def test_windows_switch_for_movement_is_obeyed(qapp_85):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton

    from udp.gui import motion
    was, motion.FORCE = motion.FORCE, False
    try:
        b = QPushButton("x")
        b.show()
        QTest.mousePress(b, Qt.LeftButton)
        assert b.graphicsEffect() is None
        QTest.mouseRelease(b, Qt.LeftButton)
        b.close()
    finally:
        motion.FORCE = was


# ------------------------------------------------------------------ the download button
class FakeManager:
    def __init__(self, items):
        self.items = {i.id: i for i in items}
        self.did = []

    def pause(self, i):
        self.did.append(("pause", i))
        self.items[i].status = "paused"

    def start(self, i):
        self.did.append(("start", i))
        self.items[i].status = "queued"


def _item(**k):
    from udp.models import DownloadItem
    return DownloadItem(url="https://example.org/a.mp4", filename="a.mp4", **k)


def test_the_button_shows_the_real_progress_and_every_state(qapp_85, moving):  # noqa: F811
    from udp.gui.download_button import DownloadButton
    b = DownloadButton("Download this")
    b.show()
    it = _item(size=1000, downloaded=0, status="queued")
    m = FakeManager([it])
    assert not b.take_click()                                                   # follows nothing: the page's own action
    b.follow([it], m)
    assert b.state == "waiting" and b.text() == "Starting…"
    it.status = "downloading"
    for have in (100, 620, 995):
        it.downloaded = have
        b.look()
        assert b.state == "running" and b.value == have / 1000 and b.text() == f"Downloading {have // 10} %"
    assert b.take_click() and m.did == [("pause", it.id)] and b.state == "paused" and "Resume" in b.text()
    assert b.take_click() and m.did[-1] == ("start", it.id) and b.state == "waiting"
    it.status, it.size, it.downloaded = "downloading", None, 5 * 1024 ** 2
    b.look()
    assert b.state == "unknown" and "%" not in b.text() and "5.00 MB" in b.text()
    a = b.icon().pixmap(22, 18).toImage()
    pump(qapp_85, 0.2)
    assert b.icon().pixmap(22, 18).toImage() != a                               # (the arc turns)
    it.status = "failed"
    b.look()
    assert b.state == "failed" and b.text() == "Failed · Try again"
    assert b.take_click() and m.did[-1] == ("start", it.id)
    it.status, it.size, it.downloaded = "completed", 1000, 1000
    b.look()
    assert b.state == "saved" and b.text() == "Saved"
    pump(qapp_85, 2.7)
    assert b.state == "ready" and b.text() == "Download this" and not b.following
    b.close()


def test_several_downloads_at_once(qapp_85):  # noqa: F811
    from udp.gui.download_button import DownloadButton
    b = DownloadButton("Download ticked")
    its = [_item(size=100, downloaded=100, status="completed"), _item(size=100, downloaded=50, status="downloading"),
           _item(size=200, downloaded=0, status="queued")]
    m = FakeManager(its)
    b.follow(its, m)
    assert b.text() == "Downloading 1 of 3" and abs(b.value - 150 / 400) < 1e-6
    b.take_click()
    assert [d for d, _i in m.did] == ["pause", "pause"] and b.text().startswith("Resume")
    m.items.clear()                                                             # removed from the list
    b.look()
    assert not b.following and b.text() == "Download ticked"


def test_find_files_button_follows_its_file(qapp_85, win, monkeypatch):  # noqa: F811
    from udp import finder as fd
    win.show_page("search")
    page = win.page("search")
    p = page.panel
    f = fd.Found(title="A book", name="a.pdf", url="https://example.org/a.pdf", ext=".pdf", source="test")
    p.f = f
    it = _item(size=1000, downloaded=420, status="downloading")
    did = []
    monkeypatch.setattr(page.m, "pause", lambda i: did.append(("pause", i)))
    p.show_state("active", it, "")
    assert p.get_b.state == "running" and p.get_b.value == 0.42 and p.get_b.isEnabled() and "42 %" in p.get_b.text()
    p.get_b.click()
    assert did == [("pause", it.id)]
    it.status = "completed"
    p.show_state("done", it, "/x/a.pdf")
    assert p.get_b.state == "saved" and p.get_b.text() == "Saved"
    p.show_state("done", it, "/x/a.pdf")                                        # (the page looks again meanwhile)
    assert p.get_b.text() == "Saved"
    pump(qapp_85, 2.4)
    assert p.get_b.text() == "Open" and p.get_b.state == "icon"


# ------------------------------------------------------------------ Downloads
@pytest.fixture()
def rows(qapp_85, win, tmp_path):  # noqa: F811
    from udp.models import DownloadItem
    win.m.queue_running = False
    big = 1024 ** 2
    out = {}
    for n, (st, size, have) in enumerate((("downloading", 480 * big, 298 * big), ("downloading", None, 61 * big),
                                          ("paused", 90 * big, 31 * big), ("failed", 12 * big, 3 * big),
                                          ("completed", 2 * big, 2 * big))):
        it = DownloadItem(url=f"https://example.org/{n}", filename=f"f{n}.zip", save_dir=str(tmp_path), size=size,
                          downloaded=have, status=st, error="HTTP 403" if st == "failed" else "", created_at=1000 + n)
        if st == "completed":
            (tmp_path / it.filename).write_bytes(b"x")
        with win.m.lock:
            win.m.items[it.id] = it
        out[f"{st}{'' if size else '?'}"] = it
    win.show_page("downloads")
    win.downloads.rebuild()
    pump(qapp_85, 0.1)
    return out


def _ring(dl, it):
    from PySide6.QtWidgets import QStyleOptionViewItem

    from udp.gui.downloads_view import C_PROG
    o = QStyleOptionViewItem()
    o.rect = dl.table.visualRect(dl.model.index(dl.model.rows.index(it), C_PROG))
    return dl.progress_delegate.ring_of(o, it)


def test_the_round_button_of_a_row_does_what_it_shows(qapp_85, win, rows, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    dl, did = win.downloads, []
    monkeypatch.setattr(win.m, "pause", lambda i: did.append(("pause", i)))
    monkeypatch.setattr(win.m, "start", lambda i: did.append(("start", i)))
    for key, does in (("downloading", "pause"), ("downloading?", "pause"), ("paused", "start"), ("failed", "start")):
        r = _ring(dl, rows[key])
        assert r is not None and dl.table.viewport().rect().contains(r)
        QTest.mouseClick(dl.table.viewport(), Qt.LeftButton, Qt.NoModifier, r.center())
        assert did[-1] == (does, rows[key].id), key
    assert _ring(dl, rows["completed"]) is None


def test_a_finished_row_shows_its_tick_for_a_moment(qapp_85, win, rows, moving, monkeypatch):  # noqa: F811
    dl, it = win.downloads, rows["downloading"]
    dl.tick()
    open(it.path, "wb").close()
    it.status, it.downloaded = "completed", it.size
    dl.tick()
    assert _ring(dl, it) is not None and dl._turn.isActive()
    pump(qapp_85, 2.4)
    assert _ring(dl, it) is None


def test_the_row_under_the_pointer_is_lit(qapp_85, win, rows):  # noqa: F811
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtTest import QTest
    dl = win.downloads
    vp = dl.table.viewport()
    row = 2
    y = dl.table.rowViewportPosition(row) + 10
    QTest.mouseMove(vp, QPoint(5, 400))
    pump(qapp_85)
    before = vp.grab().toImage()
    QTest.mouseMove(vp, QPoint(300, y))
    pump(qapp_85)
    after = vp.grab().toImage()
    assert dl.hover.row == row
    k = before.devicePixelRatio()                                               # (a screen at 125 % has more pixels)

    def at(im, x, y):
        return im.pixelColor(int(x * k), int(y * k))
    for x in (3, vp.width() // 2, vp.width() - 4):                              # the whole row, not one cell
        assert at(before, x, y - 8) != at(after, x, y - 8), x
    other = dl.table.rowViewportPosition(row + 1) + 2
    assert at(before, 3, other) == at(after, 3, other)
    qapp_85.sendEvent(vp, QEvent(QEvent.Leave))
    assert not dl.hover.isVisible()
    for key in ("grabber", "search"):
        win.show_page(key)
        page = win.grabber if key == "grabber" else win.page("search")
        assert page.hover.table is page.table


def test_sizes_are_shown_whole_at_1366(qapp_85, win, rows):  # noqa: F811
    from udp.gui.downloads_view import C_SIZE, size_text
    dl = win.downloads
    assert size_text(rows["downloading"]) == "298 of 480 MB" and size_text(rows["paused"]) == "31.0 of 90.0 MB"
    big = _item(size=int(3.25 * 1024 ** 3), downloaded=int(0.5 * 1024 ** 3), status="downloading")
    assert size_text(big) == "0.50 of 3.25 GB"
    assert size_text(_item(status="queued")) == ""
    w = dl.table.columnWidth(C_SIZE)
    for it in list(rows.values()) + [big]:
        assert dl.table.fontMetrics().horizontalAdvance(size_text(it)) + 8 <= w, (size_text(it), w)


def test_filter_buttons_are_round(qapp_85, win, rows):  # noqa: F811
    b = win.downloads.chips["all"]
    im = win.downloads.grab().toImage()
    at = b.mapTo(win.downloads, b.rect().topLeft())
    k = im.devicePixelRatio()
    corner = im.pixelColor(int(at.x() * k), int(at.y() * k))
    edge = im.pixelColor(int((at.x() + b.width() // 2) * k), int((at.y() + 0.5) * k))
    assert corner != edge and b.height() >= 26, (corner.name(), edge.name(), b.height())


# ------------------------------------------------------------------ shortcuts
def test_shortcuts_go_down_the_menu_in_order(qapp_85, win):  # noqa: F811
    from udp.gui.side_menu import KEY_ROLE
    keys = [win.nav_items[k].data(KEY_ROLE) for k in win._keys() if k in win.nav_items]
    from udp import app_keys as ak
    n = len(ak.PAGES)                                             # (31 Dec 2026: 8 in the public copy, 9 in the owner's – never a gap)
    assert n >= 8 and [p for p, _a, _l in ak.PAGES] == win._keys()[:n] and keys[:n] == [f"Ctrl+{i}" for i in range(1, n + 1)], keys


def test_a_key_you_changed_yourself_stays(settings):  # noqa: F811
    from udp import app_keys as ak
    settings.app_keys = {"app.page3": ["Ctrl+Alt+V"]}
    assert ak.keys(settings, "app.page3") == ["Ctrl+Alt+V"] and ak.keys(settings, "app.find_files") == ["Ctrl+3"]


# ------------------------------------------------------------------ the mark, empty pages, small screens
def test_an_empty_page_says_one_thing_and_offers_one_button(qapp_85, win, monkeypatch):  # noqa: F811
    did = []
    monkeypatch.setattr(win, "open_add_dialog", lambda *a, **k: did.append("add"))
    win.show_page("downloads")
    pump(qapp_85, 0.1)
    notes = {"downloads": win.downloads.empty_note, "grabber": win.grabber.empty_note}
    for key in ("search", "images", "player"):
        win.show_page(key)
        pump(qapp_85, 0.1)
        notes[key] = win.page(key).empty_note
    win.show_page("video")
    win.page("video").tabs.setCurrentWidget(win.converter_tab)
    pump(qapp_85, 0.1)
    notes["convert"] = win.converter_tab.empty_note
    for key, n in notes.items():
        assert n.isVisibleTo(n.parentWidget()) and n.line.text() and "\n" not in n.line.text(), key
        assert n.button.text() and n._action is not None, key
        assert len(n.line.text()) <= 70, key
    notes["downloads"].button.click()
    assert did == ["add"]
    win.show_page("search")
    notes["search"].button.click()
    pump(qapp_85, 0.05)
    assert win.page("search").query.hasFocus() or win.focusWidget() is win.page("search").query


def test_every_page_and_the_converter_fit_768(qapp_85, win):  # noqa: F811
    for key in [p for p, _a, _l in __import__("udp.app_keys", fromlist=["x"]).PAGES]:
        win.show_page(key)
        pump(qapp_85, 0.05)
    win.show_page("video")
    for i in range(win.page("video").tabs.count()):
        win.page("video").tabs.setCurrentIndex(i)
        pump(qapp_85, 0.05)
        assert win.minimumSizeHint().height() <= 689, i                         # (768 less the task bar and the title)
    assert win.height() == 768 and win.width() == 1366


# ------------------------------------------------------------------ speed
def test_a_click_is_answered_at_once_everywhere(qapp_85, win, rows, clock, moving):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    dl, bad = win.downloads, []

    def look(name, fn):
        ms = clock.during(name, fn, s=0.35)
        _lines.append(f"{ms:6.0f} ms  {'ok  ' if ms <= LIMIT_MS else 'SLOW'}  {name}")
        if ms > LIMIT_MS:
            bad.append(_lines[-1])
    vp = dl.table.viewport()
    look("the pointer over the list", lambda: [QTest.mouseMove(vp, QPoint(200, y)) for y in range(5, 160, 6)])
    look("a filter button", lambda: QTest.mouseClick(dl.chips["paused"], Qt.LeftButton))
    look("all again", lambda: QTest.mouseClick(dl.chips["all"], Qt.LeftButton))
    r = _ring(dl, rows["paused"])
    look("the round button of a row", lambda: QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, r.center()))
    look("a button pressed and let go", lambda: QTest.mouseClick(win.a_pause, Qt.LeftButton))
    dl.table.selectAll()
    look("the list read again", dl.tick)
    assert not bad, "\n".join(bad)


def test_the_lit_row_is_quiet_when_the_window_closes(qapp_85, monkeypatch):  # noqa: F811
    """Phase 142: the sheet over the row is gone before its table; the table's last reset called it – an error in the log at
    every close (found by test_start on his PC, 28 Dec 2026)."""
    import sys

    import shiboken6
    from PySide6.QtWidgets import QTableWidget

    from udp.gui.row_hover import RowHover
    wrong = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: wrong.append(a[1]))
    t = QTableWidget(3, 1)
    sheet = RowHover(t)
    sheet.light(1)
    assert sheet.row == 1
    shiboken6.delete(sheet)
    t.model().modelReset.emit()
    t.setRowCount(0)
    t.verticalScrollBar().valueChanged.emit(3)
    assert not wrong
