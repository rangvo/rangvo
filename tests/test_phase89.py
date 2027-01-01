"""Phase 89 – the Editor's new layout: workspaces (Edit · Colour · Audio · Text & captions · Export) over the same
project, "On this clip" with a dot for each kind of change, folding settings, dots on the timeline's clips, the
library as an icon rail, the project menu, export in one click, the side menu folded to its icons in the Editor, and
every workspace fitting a 1366 × 768 laptop screen."""
import os
import time

import pytest

from udp import vaudio, vcomp
from udp.tools import ffmpeg_exe

from .test_phase85 import media, qapp_85  # noqa: F401  (the Phase 85 test videos and Qt app)

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


def _until(app, cond, secs=60):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.03)
    return cond()


def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def _video(p, name):
    return next(c for c in p.clips if p.track(c.track).kind == "video" and p.media_of(c).path.endswith(name))


def _sound(p, name):
    return next(c for c in p.clips if p.track(c.track).kind == "audio" and p.media_of(c).path.endswith(name))


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))


@pytest.fixture()
def editor(qapp_85, settings, media):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1250, 720)
    ed.show()
    ed.import_files([media["talk"], media["shaky"]])
    assert _until(qapp_85, lambda: len(ed.project.media) >= 2, 60)
    ed.place_media(list(ed.project.media), None, 0.0)
    assert _until(qapp_85, lambda: len(ed.project.clips) >= 3, 30)
    yield ed
    ed.dirty = False
    ed.close()


def _pick(app, ed, name):
    c = _video(ed.project, name)
    ed.timeline.set_selection(set(ed.project.linked([c.id])))
    app.processEvents()
    return c


# ------------------------------------------------------------------ workspaces
def test_workspaces_show_their_panels_and_lend_the_controls(qapp_85, editor):
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    assert ed.workspace == "edit" and ed.left_stack.isVisible() and ed.right_stack.isVisible()
    assert not ed.sound_b.isVisible() and ed.export_b.isVisible()
    # Colour, "Controls below": they move under the picture, side by side; the clips on the left; scopes on
    ed.set_colour_place("below")                       # (30 Dec 2026: right of the picture is the start now – test_colour_page.py)
    ed.show_workspace("colour")
    qapp_85.processEvents()
    assert ed.colour_box.parentWidget() is ed.colour_dock and ed.colour_box.isVisible()
    assert ed.colour_lay.direction() == ed.colour_lay.Direction.LeftToRight
    assert ed.left_stack.currentWidget() is ed.colour_clips and not ed.right_stack.isVisible()
    assert ed.scopes.isVisible() and ed.bottom_stack.currentWidget() is ed.colour_dock
    assert ed.ws_bar.buttons["colour"].isChecked()
    # Audio: the mixer, the sound tools, the clip's sound
    ed.show_workspace("audio")
    qapp_85.processEvents()
    assert ed.left_stack.currentWidget() is ed.mixer and ed.sound_b.isVisible()
    assert ed.sound_page.parentWidget() is ed.audio_panel and ed.sound_box.isVisible()
    assert not ed.scopes.isVisible()                                   # (Colour had switched them on)
    assert ed.colour_box.parentWidget() is ed.colour_page               # (back in its section)
    # Text & captions, Export
    ed.show_workspace("text")
    qapp_85.processEvents()
    assert ed.left_stack.currentWidget() is ed.captions_panel and ed.text_page.parentWidget() is ed.text_panel
    assert ed.sound_page.parentWidget() is ed.sections["sound"].body.parentWidget() or \
        ed.sections["sound"].layout().indexOf(ed.sound_page) == 1
    ed.show_workspace("export")
    qapp_85.processEvents()
    assert not ed.left_stack.isVisible() and not ed.bottom_stack.isVisible() and not ed.export_b.isVisible()
    assert ed.export_panel.dlg is not None and ed.export_panel.isVisible()
    # back to Edit: everything where it was
    ed.show_workspace("edit")
    qapp_85.processEvents()
    assert ed.sections["text"].layout().indexOf(ed.text_page) == 1
    assert ed.colour_lay.direction() == ed.colour_lay.Direction.TopToBottom
    assert ed.timeline.selected and v.id in ed.timeline.selected
    # the top Export button and Ctrl+Enter open the Export workspace
    ed.export_b.click()
    assert ed.workspace == "export"
    ed.ws_bar.buttons["edit"].click()
    assert ed.workspace == "edit"


def test_export_waits_for_a_clip(qapp_85, settings):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.show()
    ed.show_workspace("export")
    assert ed.workspace == "edit" and "first" in ed.status.text()
    assert ed.bin_empty.isVisible()                                     # (an empty project: Add media…)
    ed.close()


# ------------------------------------------------------------------ the picked clip
def test_on_this_clip_lists_switches_and_takes_off(qapp_85, editor):
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    s = _sound(ed.project, "talk.mp4")
    assert ed.on_clip.empty.isVisible() and not ed.on_clip.items
    ed.apply(lambda q: q.set_grade([v.id], {"look": "warm"}), "Colour changed")
    ed.add_sound_effect("denoise")
    qapp_85.processEvents()
    kinds = [(i.kind, i.name) for i in ed.on_clip.items]
    assert ("colour", "Colour") in kinds and ("voice", vaudio.EFFECTS["denoise"]["label"]) in kinds
    assert not ed.on_clip.empty.isVisible()
    assert ed.sections["colour"].dot.isVisibleTo(ed.sections["colour"])
    assert ed.sections["sound"].dot.isVisibleTo(ed.sections["sound"])
    fx = next(i for i in ed.on_clip.items if i.kind == "voice")
    n = len(ed.undo_stack)
    fx.toggle(False)                                                   # the eye: off, one Undo step
    assert ed.project.clip(s.id).afx[0]["on"] is False and len(ed.undo_stack) == n + 1
    fx = next(i for i in ed.on_clip.items if i.kind == "voice")
    assert not fx.on
    col = next(i for i in ed.on_clip.items if i.kind == "colour")
    col.remove()
    assert ed.project.clip(v.id).grade == {}
    # a line opens its settings
    ed.sections["sound"].open(False)
    ed.on_clip.show_section.emit("sound")
    assert ed.sections["sound"].is_open() and ed.sound_box.isVisible()
    # + Add: the fixes (as the buttons allow), sound effects, transitions
    ed.on_clip._fill_add()
    texts = [a.text() for a in ed.on_clip.add_menu.actions()]
    assert "Colour & light" in texts and "Sound effect" in texts and "Transition in" in texts


def test_sections_fold_and_fit_the_clip(qapp_85, editor):
    ed = editor
    _pick(qapp_85, ed, "talk.mp4")
    sec = ed.sections
    assert sec["fixes"].is_open() and not sec["speed"].is_open()       # (the fixes open; the rest folded)
    assert not ed.speed_box.isVisible()
    sec["speed"].head.click()
    assert ed.speed_box.isVisible()
    assert sec["colour"].isVisibleTo(ed) and not sec["text"].isVisibleTo(ed)   # (a video: no Title section)
    ed.set_playhead(0.5)
    ed.add_generator("title", None, None)
    qapp_85.processEvents()
    assert sec["text"].isVisibleTo(ed) and not sec["colour"].isVisibleTo(ed)   # (a title: no Colour)
    assert ed.c_sub.text().startswith("Title")


def test_dots_on_the_timeline_open_their_settings(qapp_85, editor):
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    ed.apply(lambda q: q.set_grade([v.id], {"look": "warm"}), "Colour changed")
    ed.timeline.set_selection(set())
    ed.timeline.viewport().repaint()
    pills = [(r, cid, k) for r, cid, k in ed.timeline._pills if cid == v.id]
    assert [k for _r, _c, k in pills] == ["colour"]
    ed.sections["colour"].open(False)
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent
    pos = pills[0][0].center()
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(pos), QPointF(pos), Qt.LeftButton, Qt.LeftButton,
                     Qt.NoModifier)
    ed.timeline.mousePressEvent(ev)
    assert v.id in ed.timeline.selected and ed.sections["colour"].is_open()
    assert ed.ws_bar._dots.get("colour") == "colour"                   # (the workspace button has its dot)


# ------------------------------------------------------------------ Colour
def test_colour_clips_copy_to_all_and_before(qapp_85, editor):
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    ed.show_workspace("colour")
    qapp_85.processEvents()
    assert v.id in ed.timeline.selected
    ed.apply(lambda q: q.set_grade([v.id], {"look": "cool", "exposure": 0.3}), "Colour changed")
    ed.colour_clips.copy_to_all()
    other = _video(ed.project, "shaky.mp4")
    assert ed.project.clip(other.id).grade == {"look": "cool", "exposure": 0.3}
    ed.colour_clips.before_b.pressed.emit()
    assert ed.monitor.override is not None
    ed.colour_clips.before_b.released.emit()
    assert ed.monitor.override is None
    ed.colour_clips.strip._pick(other.id)
    assert other.id in ed.timeline.selected


# ------------------------------------------------------------------ Text & captions
def test_captions_list_edit_find_and_looks(qapp_85, editor):
    ed = editor
    ed.apply(lambda q: q.add_subtitles([(0.2, 1.0, "hello there"), (1.2, 2.0, "second line"),
                                        (2.2, 3.0, "the end")]), "Captions")
    ed.show_workspace("text")
    qapp_85.processEvents()
    cp = ed.captions_panel
    assert cp.list.count() == 3 and not cp.empty.isVisible()
    cp.find.setText("second")
    assert [cp.list.item(i).isHidden() for i in range(3)] == [True, False, True]
    cp.find.clear()
    cp._jump(cp.list.item(2))
    cid = cp.list.item(2).data(0x0100)
    assert ed.timeline.selected == {cid} and abs(ed.playhead - 2.3) < 0.05
    it = cp.list.item(2)
    it.setText(it.text().replace("the end", "THE END"))
    assert ed.project.clip(cid).gen["text"] == "THE END"
    ed.timeline.set_selection(set())
    ed.text_panel.use_look("karaoke")
    tr = ed.project.subtitles_track()
    assert all(c.gen.get("word_style") == "karaoke" for c in ed.project.on_track(tr.id))
    assert "captions" in ed.ws_bar._dots.values()
    assert ed._chip_key and ed._chip_key[0][1] == "Captions · 3"


# ------------------------------------------------------------------ Export
def test_export_cards_name_folder_estimate_and_srt(qapp_85, editor, tmp_path, monkeypatch):
    ed = editor
    ed.apply(lambda q: q.add_subtitles([(0.2, 1.0, "hello")]), "Captions")
    ed.show_workspace("export")
    ep = ed.export_panel
    d = ep.dlg
    assert d.preset.currentData() == "mp4_h264" and d.loud.currentData() == -14.0 and ep.loud_on.isChecked()
    assert "MB" in ep.estimate.text()
    ep.choose("reels")                                                  # a wide project: bars, or reframe first
    assert d.size.currentData() == (1080, 1920) and ep.wide_hint.isVisible() and ep.reframe_b.isVisible()
    ep.choose("whatsapp")
    assert d.quality.currentData() == "small" and ep.q_slider.value() == 0 and not ep.wide_hint.isVisible()
    ep.q_slider.setValue(2)
    assert d.quality.currentData() == "high"
    ep.loud_on.setChecked(False)
    assert d.loud.currentData() is None
    ep.choose("custom")
    assert d.isVisible()
    ep.name.setText("My: clip?")
    ep.folder.setText(str(tmp_path))
    assert ep.out_path() == os.path.join(str(tmp_path), "My- clip-.mp4")
    started = []
    monkeypatch.setattr(ed, "start_export", lambda out, o: started.append((out, o)))
    ep.srt.setChecked(True)
    ep.export()
    assert started and started[0][0].endswith(".mp4") and started[0][1]["preset"] == "mp4_h264"
    assert os.path.exists(os.path.join(str(tmp_path), "My- clip-.srt"))


# ------------------------------------------------------------------ the project menu, the library
def test_project_menu_and_library_rail(qapp_85, editor):
    ed = editor
    texts = [a.text() for a in ed.project_menu.actions()]
    for want in ("New project (Ctrl+N)", "New from a template", "Open… (Ctrl+O)", "Save (Ctrl+S)", "Save as…",
                 "Exchange with other editors", "Project settings (size, frame rate…)"):
        assert want in texts
    assert ed.project_b.text() == "New project"
    ed.timeline.set_selection({ed.project.clips[0].id})
    next(a for a in ed.project_menu.actions() if a.text().startswith("Project settings")).trigger()
    assert ed.props.currentIndex() == 0 and not ed.timeline.selected
    lib = ed.library
    assert list(lib.pages) == ["media", "transitions", "effects", "titles", "music"]
    lib.buttons["music"].click()
    assert lib.current() == "music"
    assert ed.music_list.count() == 0                                   # (no music file in this project)
    v = _pick(qapp_85, ed, "talk.mp4")
    item = next(ed.fx_list.item(i) for i in range(ed.fx_list.count())
                if ed.fx_list.item(i).data(0x0100) == ("afx", "denoise"))
    ed._fx_item_used(item)
    assert any(e["type"] == "denoise" for e in _sound(ed.project, "talk.mp4").afx)
    assert v.id in ed.timeline.selected


# ------------------------------------------------------------------ the main window
@pytest.fixture()
def win(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    saved = []
    monkeypatch.setattr(config, "save", lambda *a, **k: saved.append(1))
    db = Database(tmp_path / "f.db")
    m = DownloadManager(settings, db)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    qapp_85.processEvents()
    w._saved = saved
    yield w
    vp = w.page_widgets.get("video")
    if vp is not None:
        vp.editor.dirty = False
    w.close()
    m.shutdown()


def test_the_side_menu_folds_in_the_editor_and_the_tabs_sit_in_the_header(qapp_85, win, media):  # noqa: F811
    w = win
    assert not w._nav_compact and w.side_nav.width() == 210
    w.show_page("video")
    vp = w.page("video")
    bar = w.headers["video"].tabs_bar
    assert not vp.tabs.tabBar().isVisible() and bar.count() == vp.tabs.count()
    bar.setCurrentIndex(vp.tabs.indexOf(vp.editor_box))
    qapp_85.processEvents()
    assert vp.editor_shown()
    assert w._nav_compact and w.side_nav.width() == 64 and w.fold_b.isVisible()
    assert w.nav_items["video"].text() == "" and w.nav_items["video"].toolTip() == "Video & Audio"
    w.fold_b.click()                                                    # open it – and keep it open
    assert not w._nav_compact and w.s.editor_fold_nav is False and w._saved
    assert w.nav_items["video"].text() == "Video & Audio"
    w.fold_b.click()
    assert w._nav_compact and w.s.editor_fold_nav is True
    vp.tabs.setCurrentWidget(vp.quick)                                  # (another tab: the menu opens)
    qapp_85.processEvents()
    assert not w._nav_compact and bar.currentIndex() == vp.tabs.indexOf(vp.quick) and not w.fold_b.isVisible()
    vp.tabs.setCurrentWidget(vp.editor_box)
    w.show_page("downloads")
    assert not w._nav_compact
    w._grabber_count(3)
    assert w.nav_items["grabber"].text() == "Link Grabber   3"
    w.apply_packs(switch=False)                                         # (the group headings are still found)
    assert not any(w.nav.item(i).isHidden() for i in range(w.nav.count()) if not w.nav.item(i).data(0x0100))


def test_every_workspace_fits_a_laptop_screen(qapp_85, win, media):  # noqa: F811
    w = win
    w.show_page("video")
    vp = w.page("video")
    vp.tabs.setCurrentWidget(vp.editor_box)
    ed = vp.editor
    ed.import_files([media["talk"]])
    assert _until(qapp_85, lambda: len(ed.project.media) >= 1, 60)
    ed.place_media(list(ed.project.media), None, 0.0)
    assert _until(qapp_85, lambda: len(ed.project.clips) >= 2, 30)
    ed.timeline.set_selection(set(ed.project.linked([ed.project.clips[0].id])))
    for ws in ("edit", "colour", "audio", "text", "export"):
        ed.show_workspace(ws)
        _pump(qapp_85, 0.3)
        assert w.minimumSizeHint().height() <= 768 and w.height() == 768, ws
        assert ed.top_bar.width() <= ed.width()
