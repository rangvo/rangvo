"""Phase 67: the new light look – the "Clean" skin (Inter type, Lucide icons, one indigo accent), PDF Tools with its
tools in groups that open and close, one top bar per tool, the page lying centred on a grey sheet with one bar above
it, page pictures centred in the Pages panel, rows that go on to a second line on a narrow window."""
import re
from pathlib import Path

from .test_phase34 import _open, app, make, pump, wait  # noqa: F401  (app: the shared Qt fixture)

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ the look
def test_clean_is_the_default_and_everyone_gets_it_once():
    from udp import config
    assert config.Settings().skin == "Clean"
    old = config.Settings.from_dict({"skin": "Paper"})                  # settings from before Phase 67
    assert old.skin == "Clean" and old.look_version == 67
    chosen = config.Settings.from_dict({"skin": "Paper", "look_version": 67})   # chosen again afterwards: kept
    assert chosen.skin == "Paper"
    from udp.gui import theme
    assert "Clean" in theme.SKINS and list(theme.SKINS)[0] == "Clean"
    assert {"Paper", "Dark"} & set(theme.SKINS)                        # (the other skins are still there)
    assert theme.set_skin("No such skin") == "Clean"


def test_inter_and_lucide_come_with_the_app(app):  # noqa: F811
    from PySide6.QtGui import QFontDatabase
    from udp.gui import theme
    for f in ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf", "OFL-Inter.txt"):
        assert (ROOT / "assets" / "fonts" / f).exists(), f
    for f in ("lucide.ttf", "lucide-charmap.json", "LICENSE-lucide.txt"):
        assert (ROOT / "assets" / "icons" / f).exists(), f
    theme.load_fonts()
    assert "Inter" in QFontDatabase.families()
    theme.set_skin("Clean")
    assert "'Inter'" in theme.build_qss().split("font-family", 1)[1][:40]


def test_every_icon_the_app_asks_for_is_drawn(app):  # noqa: F811
    """One family (Lucide, 2 px lines) wherever it has the picture; Material Design only for the few it lacks or
    that must be filled (stars, ticks). A name that exists in neither would draw nothing."""
    import qtawesome as qta
    from udp.gui import theme
    assert theme.lucide_name("delete-outline") == "trash-2"            # (not a "backspace" key)
    assert theme.lucide_name("content-save-outline") == "save"
    assert theme.lucide_name("star") == ""                            # (kept filled)
    names = set()
    for p in (ROOT / "udp").rglob("*.py"):
        names |= set(re.findall(r"""theme\.icon\(\s*["']([a-z0-9-]+)["']\s*[,)]""", p.read_text(encoding="utf-8")))
    names |= {"chevron-down", "chevron-right"}          # (Phase 142: "chevron-" + arrow, download_rows.py, is made of two parts)
    assert len(names) > 150
    luc = sum(1 for n in names if theme.lucide_name(n))
    assert luc / len(names) > 0.85, luc
    missing = []
    for n in sorted(names):
        if theme.lucide_name(n):
            continue
        try:
            qta.icon(f"mdi6.{n}")
        except Exception:  # noqa: BLE001
            missing.append(n)
    assert not missing, missing


# ------------------------------------------------------------------ PDF Tools: groups on the left
def test_tools_are_in_groups_that_open_and_close(app, settings):  # noqa: F811
    from udp.gui.pdf_page import CATEGORIES, TOOLS, PdfToolsPage
    keys = [t[0] for t in TOOLS]
    grouped = [k for _g, members in CATEGORIES for k in members]
    assert sorted(grouped) == sorted(keys)                            # every tool in exactly one group – none lost
    page = PdfToolsPage(settings)
    page.resize(1300, 800)
    page.show()
    pump(app, 0.3)
    nav = page.nav
    page.keep_groups.setChecked(False)                                # (Phase 71: one group at a time – a choice now)
    opened = lambda: [g.isExpanded() for g in nav.groups]             # noqa: E731
    assert opened() == [True, False, False, False]                   # Edit – the one used most – open
    got = []
    nav.currentRowChanged.connect(got.append)
    page.show_tool("scan")                                            # chosen from elsewhere (a file dropped…)
    pump(app, 0.2)
    assert opened() == [False, True, False, False] and got == []      # its group opens; not asked for twice
    assert page.nav.groups[1].child(0).isHidden() is False
    nav.setCurrentRow(keys.index("sign"))                              # chosen in the list
    pump(app, 0.2)
    assert opened() == [False, False, False, True] and got == [keys.index("sign")]
    assert page.stack.currentWidget() is page._holders["sign"]
    nav._clicked(nav.groups[2])                                       # a group's name: opens it (and only it)
    assert opened() == [False, False, True, False]
    nav._clicked(nav.groups[2])
    assert opened() == [False, False, False, False]
    assert nav.currentRow() == keys.index("sign") and nav.count() == len(TOOLS)
    assert nav.items["merge"].toolTip(0)                               # (the description: on the tool's name)


def test_one_top_bar_per_tool_and_none_left_empty(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 3))
    assert ed.head_bar.isAncestorOf(ed.file) and ed.head_bar.isAncestorOf(ed.save_b)
    assert ed.head_bar.isAncestorOf(ed.keys_b) and ed.head_bar.isAncestorOf(ed.pages_b)
    assert not ed._head[0].isVisible()                               # (the old title + description: gone)
    for key in ("compress", "split", "ocr", "protect", "redact", "sign", "forms"):
        t = page.show_tool(key)
        pump(app, 0.1)
        assert t.head_bar is not None and t.head_bar.isAncestorOf(t.file), key
        assert t.head_bar.isAncestorOf(t.keys_b), key
    for key in ("merge", "compare", "batch"):                           # no one file: no bar with nothing in it
        t = page.show_tool(key)
        pump(app, 0.1)
        assert t.head_bar is None and not t.keys_b.isVisibleTo(t), key   # (Phase 88: the page's ? instead)
    sc = page.show_tool("scan")                                          # the scanner's settings are its top bar
    pump(app, 0.2)
    assert sc.top_bar.isAncestorOf(sc.scan_b) and sc.top_bar.isAncestorOf(sc.keys_b)


def test_the_window_stays_narrow_enough_for_a_laptop(app, settings, tmp_path):  # noqa: F811
    """Every tool opened once (the stack keeps the widest): PDF Tools still fits a 1366-pixel screen beside the
    app's own list (it used to need 1657 once Scan had been opened)."""
    from udp.gui.pdf_page import TOOLS
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 3))
    for key, *_ in TOOLS:
        page.show_tool(key)
        pump(app, 0.15)
    pump(app, 0.3)
    assert page.minimumSizeHint().width() <= 1110, page.minimumSizeHint()


# ------------------------------------------------------------------ the page and its bar
def test_the_page_lies_centred_with_one_bar_above_it(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 3))
    v = ed.view
    v.set_zoom(0.5)
    pump(app, 0.5)
    c, sheet = v.canvas, v.sheet
    assert v.area.widget() is sheet and sheet.objectName() == "docCanvas"
    assert abs(c.geometry().center().x() - sheet.width() / 2) <= 2      # centred left–right
    assert c.y() == v.MARGIN
    for w in v._doc_widgets:
        assert w.isVisible()
    assert not v.empty.isVisible()
    ed.close_file()
    pump(app, 0.3)
    assert v.empty.isVisible() and not c.isVisible()
    assert "Open a PDF" in v.empty_title.text()
    assert not any(w.isVisible() for w in v._doc_widgets)              # nothing to turn or zoom yet
    assert v.bar.isVisible()                                          # (the Edit tool's own buttons stay)
    sign = page.show_tool("sign")
    pump(app, 0.2)
    assert not sign.view.bar.isVisible()                               # a bar with nothing in it: not shown


def test_the_bar_shows_names_icons_or_two_lines(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 3))
    v = ed.view
    page.resize(2400, 900)
    assert wait(app, lambda: v._lvl == "full", 5)
    assert not hasattr(ed, "show_boxes")                               # (Phase 97: the Boxes switch is gone)
    assert v.width() >= v._full_w
    page.resize(1300, 800)                                              # (the props on the right take room)
    pump(app, 0.4)
    assert v._lvl in ("icons", "rows")
    ed.pages_b.click()                                                  # the Pages panel hidden: more room
    pump(app, 0.4)
    lvl_wide = v._lvl
    ed.pages_b.click()
    pump(app, 0.4)
    order = ["rows", "icons", "full"]
    assert order.index(lvl_wide) >= order.index(v._lvl)
    if v._lvl == "rows":                                              # the tool's buttons on a second line
        assert v.line2.indexOf(ed.mrow_w) >= 0
    # nothing squeezed out of sight: every button in the bar is at least its own minimum width
    from PySide6.QtWidgets import QToolButton
    for b in v.bar.findChildren(QToolButton):
        if b.isVisible():
            assert b.width() >= b.minimumSizeHint().width() - 1, b.toolTip()


def test_ctrl_wheel_keeps_the_point_under_the_mouse(app, settings, tmp_path):  # noqa: F811
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 2))
    v = ed.view
    v.set_zoom(1.0)
    pump(app, 0.4)
    vp = v.area.viewport()
    anchor = QPoint(vp.width() // 2, 200)
    before = v.canvas.mapFrom(vp, anchor)
    ev = QWheelEvent(QPointF(v.canvas.mapFrom(vp, anchor)), v.canvas.mapToGlobal(v.canvas.mapFrom(vp, anchor)),
                     QPoint(0, 0), QPoint(0, 120), Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(v.canvas, ev)
    assert wait(app, lambda: abs(v.zoom_factor() - 1.1) < 0.02, 3)
    pump(app, 0.4)
    after = v.canvas.mapFrom(vp, anchor)
    ratio = v.zoom_factor() / 1.0
    assert abs(after.x() - before.x() * ratio) < 12 and abs(after.y() - before.y() * ratio) < 12


def test_page_pictures_are_centred_in_the_pages_panel(app, settings, tmp_path):  # noqa: F811
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 4))
    panel = ed.pages
    assert wait(app, lambda: panel.list.count() == 4, 5)
    pump(app, 0.5)
    lst = panel.list
    mid = lst.viewport().width() / 2
    for i in range(lst.count()):
        r = lst.visualItemRect(lst.item(i))
        assert abs(r.center().x() - mid) <= 3, (i, r, mid)              # (they used to hug the left edge)
    ed.pages_b.click()
    ed.pages_b.click()
    page.resize(1500, 800)
    pump(app, 0.5)
    mid = lst.viewport().width() / 2
    r = lst.visualItemRect(lst.item(0))
    assert abs(r.center().x() - mid) <= 3


# ------------------------------------------------------------------ rows that wrap
def test_a_row_goes_on_to_a_second_line_when_narrow(app):  # noqa: F811
    from PySide6.QtWidgets import QPushButton, QWidget
    from udp.gui.flow import flow_of
    w = QWidget()
    buttons = [QPushButton(f"Button number {i}") for i in range(8)]
    go = QPushButton("Go")
    lay = flow_of(buttons, w, right=(go,))
    one = lay.heightForWidth(4000)
    two = lay.heightForWidth(500)
    assert two >= 2 * one
    assert lay.minimumSize().width() < 300                             # (as narrow as its widest button)
    w.resize(4000, one)
    w.show()
    pump(app, 0.2)
    assert len({b.y() for b in buttons}) == 1
    assert go.geometry().right() >= 4000 - 2                            # the right-end button: at the right edge
    w.resize(500, two)
    pump(app, 0.2)
    assert len({b.y() for b in buttons}) > 1
    assert all(b.geometry().right() <= 500 for b in buttons + [go])
    go.hide()
    assert lay.heightForWidth(500) <= two
