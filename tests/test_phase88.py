"""Phase 88 – fixes and app-wide rules (the owner's review of 2.47.0, 16 Nov 2026):
Quick edit shows the video as soon as it is added (and nothing is left behind when it is taken out); the Editor's
"Quick edit choices" card takes back or changes every choice; linked clips are picked together everywhere (Alt: one);
a caption on top no longer swallows every click on the picture; buttons that can't work yet are dimmed and say why;
the explanations moved off the pages into Settings → Help & tips (a ? on every page); three skins."""
import os
import time

import pytest

from udp import vcomp, vfix, vquick
from udp import vedit as ve
from udp.tools import ffmpeg_exe

from .test_phase85 import media, qapp_85  # noqa: F401  (the Phase 85 test videos and Qt app)

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))


def _until(app, cond, secs=120):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.03)
    return cond()


# ------------------------------------------------------------------ Quick edit: the preview
def test_quick_edit_shows_the_video_at_once_and_leaves_nothing_behind(qapp_85, settings, media):  # noqa: F811
    from udp.gui.bridge import init_ui_relay
    from udp.gui.quick_edit import QuickEditTab
    init_ui_relay()
    q = QuickEditTab(settings)
    q.resize(1200, 720)
    q.show()
    q.add_files([media["talk"]])
    assert _until(qapp_85, lambda: q.compare.before is not None, 60)    # (before "Make my video")
    assert q.compare.after is None and q.when_box.isVisible()
    q.add_files([media["shaky"]])
    assert _until(qapp_85, lambda: q._shown == media["shaky"] and q.compare.before is not None, 60)
    q.show_file(media["talk"])
    assert q._shown == media["talk"]
    q.when.blockSignals(True)
    q.when.setValue(0)
    q.when.blockSignals(False)
    q.toggle_play()
    assert _until(qapp_85, lambda: q.when.value() > 50, 30)             # (Play moves through the video)
    q.toggle_play()
    q.remove_file(media["talk"])
    assert _until(qapp_85, lambda: q._shown == media["shaky"], 30)
    q.remove_file(media["shaky"])
    qapp_85.processEvents()
    assert q.compare.before is None and q.compare.after is None and not q.when_box.isVisible()   # (no ghost)
    q.close()


# ------------------------------------------------------------------ the project remembers Quick edit
def test_quick_edit_choices_are_kept_in_the_project(media):
    r = vquick.build([media["talk"]], "talk", {"colour": True, "loud": True, "cut": True})
    p = r["project"]
    assert p.quick["files"] == [media["talk"]] and p.quick["purpose"] == "talk"
    assert p.quick["steps"]["cut"] and p.quick["loud"] == vquick.LOUD_TARGET
    v = next(c for c in p.clips if p.track(c.track).kind == "video")
    assert v.fixes.get("colour")
    again = ve.Project.from_dict(p.to_dict())
    assert again.quick == p.quick


def test_layer_local_maps_back_onto_the_picture():
    p = ve.Project.new()
    m = ve.Media(id="m", path="x.png", kind="image", duration=5, width=200, height=100)
    p.media[m.id] = m
    c = ve.Clip("c", "m", p.tracks_of("video")[0].id, 0.0, 0.0, 5.0)
    p.clips.append(c)
    L = p.layer(c, 0.0)
    for x, y in ((L.cx, L.cy), *L.corners()):
        u, v = L.local(x, y)
        assert -0.01 <= u <= 1.01 and -0.01 <= v <= 1.01
    assert L.local(L.cx, L.cy) == pytest.approx((0.5, 0.5))


# ------------------------------------------------------------------ the Editor
@pytest.fixture()
def editor(qapp_85, settings):  # noqa: F811
    from udp.gui.bridge import init_ui_relay
    from udp.gui.video_editor import EditorTab
    init_ui_relay()
    ed = EditorTab(settings)
    ed.resize(1366, 760)
    ed.show()
    yield ed
    ed.dirty = False
    ed.close()


def _load(app, ed, files):
    ed.import_files(files)
    assert _until(app, lambda: len([m for m in ed.project.media.values() if not m.generated]) >= len(files), 60)
    ed.place_media([m.id for m in ed.project.media.values() if not m.generated], None, 0.0)
    assert _until(app, lambda: len(ed.project.clips) >= len(files), 30)


def test_linked_clips_are_picked_together_everywhere(qapp_85, editor, media, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    ed = editor
    _load(qapp_85, ed, [media["talk"], media["shaky"]])
    ids = [c.id for c in ed.project.clips]
    ed.apply(lambda p: p.link(ids), "Linked")
    v = next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video")
    ed._monitor_picked(v.id)                                      # a click on its picture in the monitor
    assert ed.timeline.selected == set(ids)
    monkeypatch.setattr(QApplication, "keyboardModifiers", staticmethod(lambda: Qt.AltModifier))
    ed._monitor_picked(v.id)
    assert ed.timeline.selected == {v.id}                         # Alt: this one only
    monkeypatch.undo()
    tl = ed.timeline
    ed.timeline.fit()
    qapp_85.processEvents()
    tl.set_selection(set())
    pt = tl.clip_rect(v).center().toPoint()
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, pt)
    assert tl.selected == set(ids)
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.AltModifier, pt)
    assert tl.selected == {v.id}


def test_a_caption_on_top_doesnt_swallow_every_click(qapp_85, editor, media):  # noqa: F811
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest
    from udp import vtitles
    ed = editor
    _load(qapp_85, ed, [media["talk"]])
    ed.apply(lambda p: p.add_subtitles([(0.0, 3.0, "Hello there friends")]), "caps")
    ed.set_playhead(1.0)
    _until(qapp_85, lambda: ed.monitor.canvas.img is not None, 20)
    p = ed.project
    cv = ed.monitor.canvas
    fr = cv.frame_rect()
    cap = next(c for c in p.clips if p.media_of(c).kind == "title")
    vid = next(c for c in p.clips if p.media_of(c).kind == "video" and p.track(c.track).kind == "video")
    img = vtitles.render("title", cap.gen, 320, 180, 1.0, cap.dur)
    pts = [(x, y) for y in range(0, 180, 2) for x in range(0, 320, 2) if img.pixelColor(x, y).alpha() > 200]
    wx = sum(x for x, _ in pts) / len(pts) / 320 * p.width
    wy = sum(y for _, y in pts) / len(pts) / 180 * p.height

    def at(px, py):
        return QPointF(fr.left() + px / p.width * fr.width(), fr.top() + py / p.height * fr.height()).toPoint()
    ed.timeline.set_selection(set())
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(p.width / 2, p.height * 0.25))
    assert vid.id in ed.timeline.selected and cap.id not in ed.timeline.selected
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(wx, wy))
    assert cap.id in ed.timeline.selected
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, at(p.width * 0.1, p.height * 0.2))
    assert vid.id in ed.timeline.selected


def test_quick_edit_choices_card_takes_back_and_changes(qapp_85, editor, media):  # noqa: F811
    from udp.gui.video_editor import ExportDialog
    ed = editor
    r = vquick.build([media["talk"]], "talk", {"colour": True, "voice": True, "loud": True, "cut": True,
                                               "music": True, "handheld": "Breathing"}, {"music": media["music"]})
    ed._set_project(r["project"].copy())
    qapp_85.processEvents()
    Q = ed.quick_choices
    assert Q.isVisible()
    assert all(Q.ticks[k].isChecked() for k in ("colour", "voice", "handheld", "cut", "music"))
    assert not Q.ticks["tall"].isChecked() and Q.loud.isChecked()
    ids = Q._clip_ids()
    Q.ticks["colour"].setChecked(False)                          # on the clips: at once
    assert not vfix.state(ed.project, ids)["colour"]
    Q.ticks["handheld"].setChecked(False)
    assert not vfix.state(ed.project, ids)["handheld"]
    Q.music_vol.setValue(-12)
    Q.music_vol.sliderReleased.emit()
    assert ed.project.clip(Q._music_ids()[0]).gain_db == -12
    Q.loud.setChecked(False)
    assert ExportDialog(ed).loud.currentData() is None
    Q.loud.setChecked(True)
    assert ExportDialog(ed).loud.currentData() == vquick.LOUD_TARGET
    d0 = ed.project.duration()
    Q.ticks["cut"].setChecked(False)                             # the whole video: made again
    assert Q.again.isVisible() and "made again" not in Q.again_l.text().lower() or Q.again.isVisible()
    n = len(ed.undo_stack)
    Q.again_b.click()
    assert _until(qapp_85, lambda: not Q.busy, 300)
    assert ed.project.duration() > d0 + 1 and len(ed.undo_stack) == n + 1
    assert not ed.project.quick["steps"].get("cut") and not Q.again.isVisible()
    assert ed.project.clip(Q._music_ids()[0]).gain_db == -12      # (the volume set here is kept)
    assert not vfix.state(ed.project, Q._clip_ids())["colour"]   # (and the clip choices as they were)
    ed.undo()
    assert ed.project.duration() == pytest.approx(d0, abs=0.05) and Q.ticks["cut"].isChecked()


# ------------------------------------------------------------------ the "not available yet" rule
def test_ready_fades_says_why_and_comes_alive(qapp_85):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QGraphicsOpacityEffect, QPushButton
    from udp.gui import ready
    state = {"ok": False}
    clicks = []
    b = QPushButton("Rotate")
    b.setToolTip("Rotate the page")
    b.clicked.connect(lambda: clicks.append(1))
    b.show()
    ready.needs(b, lambda: state["ok"], "Open a PDF first")
    assert ready.waiting(b) and b.isEnabled()                     # (faded, not switched off)
    assert isinstance(b.graphicsEffect(), QGraphicsOpacityEffect)
    assert b.toolTip() == "Open a PDF first"                      # (only what it needs – short)
    QTest.mouseClick(b, Qt.LeftButton)                            # a click: the reason, not the action
    assert clicks == []
    state["ok"] = True                                            # ready – and a click at once goes through
    QTest.mouseClick(b, Qt.LeftButton)                            # (before the next check, too)
    assert clicks == [1] and not ready.waiting(b) and b.graphicsEffect() is None
    assert b.toolTip() == "Rotate the page"
    b.close()


def _dimmed(root):
    from PySide6.QtWidgets import QAbstractButton
    return {(b.text() or getattr(b, "_ready_tip", "") or b.toolTip()).split(" (")[0].replace("&&", "&")
            for b in root.findChildren(QAbstractButton) if getattr(b, "_ready_off", False)}


def test_pdf_buttons_are_dimmed_until_a_pdf_is_open(qapp_85, settings, tmp_path):  # noqa: F811
    import pymupdf as fitz
    from udp.gui import ready
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    page.resize(1300, 800)
    page.show()
    page.show_tool("edit")
    qapp_85.processEvents()
    t = page.tool("edit")
    ready.refresh()
    assert ready.waiting(t.modes.button(1)) and "Open a PDF first" in t.modes.button(1).toolTip()
    assert ready.waiting(t.undo_b) and ready.waiting(t.pages.delete_b)
    for key, must in (("split", {"Split"}), ("protect", {"Lock", "Remove protection"}),
                      ("redact", {"Find", "Mark an area…", "Clear marks", "Redact & save"}),
                      ("merge", {"Merge", "Remove", "Clear all"}), ("compare", {"Compare", "Swap"}),
                      ("batch", {"Start"}), ("to", {"Create PDF"})):
        page.show_tool(key)
        ready.refresh()
        assert must <= _dimmed(page.tool(key)), key
    tip = page.tool("split").go.toolTip()
    assert tip.startswith("Open a PDF first")
    files = []
    for n in "ab":
        f = tmp_path / f"{n}.pdf"
        d = fitz.open()
        d.new_page().insert_text((72, 72), "Hello")
        d.save(f)
        files.append(str(f))
    page.show_tool("split")
    page.tool("split").file.set(files[0])
    _until(qapp_85, lambda: not ready.waiting(page.tool("split").go), 10)
    ready.refresh()
    assert not ready.waiting(page.tool("split").go) and not _dimmed(page.tool("split"))
    assert page.tool("split").go.toolTip() == "" or "Open a PDF first" not in page.tool("split").go.toolTip()
    page.show_tool("merge")                                       # (the open tool is the one kept up to date)
    m = page.tool("merge")
    m.table.setRowCount(0)                                        # (it may have taken the open PDF already)
    m.open_path(files[0])
    ready.refresh()
    assert "Merge" in _dimmed(m) and "Clear all" not in _dimmed(m)    # (one file: not enough to merge yet)
    m.open_path(files[1])
    ready.refresh()
    assert "Merge" not in _dimmed(m)
    page.show_tool("compare")
    c = page.tool("compare")
    c.old.set(files[0])
    c.new.set(files[1])
    ready.refresh()
    assert not _dimmed(c)
    page.close()


def test_the_rule_never_switches_a_control_on_or_off(qapp_85):  # noqa: F811
    from PySide6.QtWidgets import QPushButton
    from udp.gui import ready
    ok = [False]
    b = QPushButton("Go")
    b.setToolTip("Do it")
    ready.needs(b, lambda: ok[0], "Open a file first")
    assert b.isEnabled() and b.toolTip() == "Open a file first"
    b.setToolTip("Do it now")                                     # (its own code changes the tip meanwhile)
    ok[0] = True
    ready.refresh()
    assert b.isEnabled() and b.toolTip() == "Do it now"
    b.setEnabled(False)                                           # (switched off on purpose by its own code …)
    ok[0] = False
    ready.refresh()
    ok[0] = True
    ready.refresh()
    assert not b.isEnabled()                                      # (… stays off: the rule never switches it on)


def test_player_convert_and_images_say_what_they_need(qapp_85, settings, tmp_path):  # noqa: F811
    from udp.converter import ConverterQueue
    from udp.gui import ready
    from udp.gui.bridge import init_ui_relay
    from udp.gui.converter_tab import ConverterTab
    from udp.gui.images_page import ImagesPage
    from udp.gui.player_page import PlayerPage
    init_ui_relay()
    pl = PlayerPage(settings)
    pl.show()
    ready.refresh()
    assert {"Play / pause", "Back 10 s", "Forward 10 s", "Stop", "A-B", "Snapshot", "Clear", "Save"} <= _dimmed(pl)
    pl.playlist.addItem("x.mp4")
    ready.refresh()
    assert "Play / pause" not in _dimmed(pl) and "Clear" not in _dimmed(pl) and "Stop" in _dimmed(pl)
    pl.close()
    q = ConverterQueue(settings)
    t = ConverterTab(q, settings)
    t.show()
    ready.refresh()
    assert {"Start", "Clear", "Open", "Show in folder"} <= _dimmed(t)        # (the rest: the ⋯ menu, greyed there)
    t.files.addItem(str(tmp_path / "a.mp4"))
    ready.refresh()
    assert "Start" not in _dimmed(t) and "Clear" not in _dimmed(t)
    t.op.setCurrentIndex(t.op.findData("merge"))
    ready.refresh()
    assert "Start" in _dimmed(t)                                  # (merging needs two)
    im = ImagesPage(settings)
    im.show()
    ready.refresh()
    assert {"Convert all", "Clear", "Remove"} <= _dimmed(im)
    im.list.addItem("a.png")
    ready.refresh()
    assert "Convert all" not in _dimmed(im)


def test_editor_buttons_and_menus_wait_for_clips(qapp_85, editor, media):  # noqa: F811
    from PySide6.QtWidgets import QMenu
    from udp.gui import ready
    ed = editor
    ready.refresh()
    assert {"Play / pause", "Render", "Clean up a talk…", "Loudness…"} <= _dimmed(ed)
    acts = {a.text(): a for m in ed.findChildren(QMenu) for a in m.actions()}
    for m in ed.findChildren(QMenu):
        m.aboutToShow.emit()
    assert not acts["Cut on the beat…"].isEnabled()
    assert acts["Cut on the beat…"].toolTip().startswith("Select a clip")
    _load(qapp_85, ed, [media["talk"]])
    ready.refresh()
    assert not ({"Play / pause", "Render", "Clean up a talk…", "Loudness…"} & _dimmed(ed))
    ed.timeline.set_selection({ed.project.clips[0].id})
    for m in ed.findChildren(QMenu):
        m.aboutToShow.emit()
    assert acts["Cut on the beat…"].isEnabled() and acts["Loudness of the timeline…"].isEnabled()


# ------------------------------------------------------------------ Help & tips, three skins
def test_explanations_moved_into_help_and_tips():
    from udp import app_keys
    from udp.help_text import MORE_TIPS
    assert sum(len(t) for t in MORE_TIPS.values()) == 34            # (Phase 91: seven new tips; 31 Dec 2026: two belong to
    #                                                                 a page only some copies have, they came along with it)
    for area, tips in MORE_TIPS.items():
        assert area in dict(app_keys.AREAS) or area == "player"
        assert all(t in app_keys.TIPS[area] for t in tips)
    assert any("cross-dissolve" in t for t in app_keys.TIPS["editor"])


def test_help_section_search_and_the_page_button(qapp_85, settings, monkeypatch):  # noqa: F811
    from udp.gui.settings_dialog import SettingsDialog
    dlg = SettingsDialog(settings, None)
    names = [dlg.sections.tabText(i) for i in range(dlg.sections.count())]
    assert "Help & tips" in names and "Keys & tips" not in names
    dlg.show_section("Keys & tips", "editor")                     # (the old name still opens it)
    assert dlg.sections.tabText(dlg.sections.list.currentRow()) == "Help & tips"
    assert dlg.keys_area.currentData() == "editor"
    dlg.keys_area.setCurrentIndex(0)
    dlg.help_find.setText("cross-dissolve")
    html = dlg.tips.toHtml()
    assert "Ctrl+D" in html and "Find a tool" not in html
    dlg.help_find.setText("zzzz nothing")
    assert "Nothing found" in dlg.tips.toPlainText()
    dlg.close()


def test_three_skins_and_the_old_ones_move_over(tmp_path):
    from udp import config
    from udp.gui import theme
    assert list(theme.SKINS) == ["Clean", "Dark", "Paper"]
    assert theme.set_skin("Sunset") == "Dark" and theme.set_skin("Light") == "Clean"
    assert theme.set_skin("AMOLED black") == "Dark"
    for old, new in (("Midnight blue", "Dark"), ("Light", "Clean"), ("Sunset", "Dark")):
        assert config.Settings.from_dict({"skin": old, "look_version": 88}).skin == new
    assert config.Settings.from_dict({"skin": "Paper", "look_version": 88}).skin == "Paper"
    theme.set_skin("Clean")


# ------------------------------------------------------------------ second round: short tooltips, tidier pages
def test_tooltips_are_a_name_and_a_key_the_rest_is_in_help():
    """The owner: "name the button like Play / Pause and its keyboard shortcut … crisp … understandable not
    explanatory". No tooltip written in the code is longer than a short name and its key."""
    import ast
    import pathlib
    long = []
    for p in pathlib.Path("udp/gui").glob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "setToolTip" and n.args:
                a = n.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str) and len(a.value) > 45:
                    long.append(f"{p.name}:{n.lineno}")
                elif isinstance(a, ast.JoinedStr):
                    text = "".join(x.value if isinstance(x, ast.Constant) else "{}" for x in a.values)
                    if len(text) > 45:
                        long.append(f"{p.name}:{n.lineno}")
    assert not long, long
    from udp import app_keys as ak
    from udp.help_text import FROM_TOOLTIPS
    assert sum(len(v) for v in FROM_TOOLTIPS.values()) >= 100        # (what they said is kept – in Help & tips)
    assert any("Render" in t for t in ak.TIPS["editor"]) and ak.TIPS["settings"]
    assert "settings" in dict(ak.AREAS)


def test_player_more_menu_and_buttons_shown_only_while_on(qapp_85, settings):  # noqa: F811
    from udp.gui.bridge import init_ui_relay
    from udp.gui.player_page import PlayerPage
    init_ui_relay()
    pl = PlayerPage(settings)
    pl.resize(1200, 760)
    pl.show()
    qapp_85.processEvents()
    for w in (pl.snap_b, pl.cast_b, pl.loop, pl.shuffle, pl.ab_b, pl.rec_b, pl.min_b, pl.pip_b):
        assert not w.isVisible()
    assert pl.more_b.isVisible()
    m = pl.more_b.menu()
    m.aboutToShow.emit()
    acts = {a.text().split("\t")[0]: a for a in m.actions()}
    assert {"Repeat", "Shuffle", "A-B loop", "Record the stream", "Minimal view", "Picture in picture"} <= set(acts)
    assert not acts["A-B loop"].isEnabled()                     # (nothing playing)
    acts["Shuffle"].trigger()
    assert pl.shuffle.isChecked()
    rep = acts["Repeat"].menu()
    rep.actions()[2].trigger()
    assert pl.loop.currentData() == "all"
    acts["Minimal view"].trigger()
    assert pl.minimal and pl.min_b.isVisible()                  # (shown while on – a click turns it off)
    pl.min_b.click()
    assert not pl.minimal and not pl.min_b.isVisible()
    pl.close()


def test_convert_queue_menu_editor_playback_button_grabber_filters(qapp_85, settings, editor, tmp_path):  # noqa: F811
    from PySide6.QtWidgets import QPushButton
    from udp.converter import ConverterQueue
    from udp.gui.converter_tab import ConverterTab
    from udp.gui.grabber_tab import GrabberTab
    from udp.gui.bridge import init_ui_relay
    init_ui_relay()
    t = ConverterTab(ConverterQueue(settings), settings)
    t.show()
    texts = {b.text() for b in t.findChildren(QPushButton) if b.isVisible()}
    assert {"Open", "Show in folder"} <= texts and not ({"Cancel", "Retry", "Clear finished"} & texts)
    t.job_menu.aboutToShow.emit()
    acts = {a.text(): a for a in t.job_menu.actions() if a.text()}
    assert set(acts) == {"Cancel", "Retry", "Remove", "Clear finished"}
    assert not acts["Retry"].isEnabled() and acts["Retry"].toolTip().startswith("Select")
    ed = editor
    assert ed.pb_open.isVisible() and not ed.pb_proxy.isVisible()
    ed.open_playback_settings()
    qapp_85.processEvents()
    assert ed.pb_dialog.isVisible() and ed.pb_proxy.isVisible()
    ed.pb_dialog.hide()
    from udp.db import Database
    from udp.manager import DownloadManager
    m = DownloadManager(settings, Database(str(tmp_path / "g.db")))
    m.stop_queue()
    g = GrabberTab(m, settings)
    g.show()
    qapp_85.processEvents()
    assert g.filters_b.isVisible() and not g.presets.isVisible()
    g._fill_filters_menu()
    names = [a.text() for a in g.filters_menu.actions() if a.text()]
    assert "Save these filters…" in names
    g._all_tick_look()
    assert g.all_tick.isVisible() and not g.all_tick.isEnabled()          # (no files yet)
    g.close()
    m.shutdown()
