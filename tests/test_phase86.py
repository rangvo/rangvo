"""Phase 86 – the Editor tidied: one-click fixes on the picked clip (Colour & light, Steady, Clear voice, Handheld feel
– on and off again –, Cut pauses, Tall 9:16, each one Undo step), the Smart tools in sight (in the clip panel, and
for the whole video when nothing is picked), Quick edit's fixes shown as on in the Editor, and the Editor fitting a
1366 × 768 laptop screen."""
import os
import time

import pytest

from udp import vcomp, vfix, vquick
from udp import vedit as ve
from udp.tools import ffmpeg_exe

from .test_phase85 import _jitter, media, qapp_85  # noqa: F401  (the Phase 85 test videos and Qt app)

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))   # (the steadied copies go to a folder of its own)


def _project(*files):
    p = ve.Project.new()
    for f in files:
        m = p.add_media(f)
        p.place(m.id, p.tracks_of("audio" if m.kind == "audio" else "video")[0].id, p.duration())
    return p


def _video(p, name):
    return next(c for c in p.clips if p.track(c.track).kind == "video" and p.media_of(c).path.endswith(name))


def _sound(p, name):
    return next(c for c in p.clips if p.track(c.track).kind == "audio" and p.media_of(c).path.endswith(name))


# ------------------------------------------------------------------ the engine (vfix)
def test_colour_goes_on_and_off_and_is_saved(media):
    p = _project(media["talk"])
    v = _video(p, "talk.mp4")
    grades = vfix.find_colour(p.copy(), [v.id])
    assert grades[v.id] and set(grades[v.id]) <= {"lift", "gamma", "gain", "saturation", "contrast", "exposure"}
    vfix.apply_colour(p, grades)
    assert v.grade and vfix.state(p, [v.id])["colour"]
    # the sound clip picked stands for its picture too
    assert vfix.state(p, [_sound(p, "talk.mp4").id])["colour"]
    again = ve.Project.from_dict(p.to_dict())                     # (kept in the project file)
    assert vfix.state(again, [v.id])["colour"]
    vfix.remove_colour(p, [v.id])
    assert v.grade == {} and not vfix.state(p, [v.id])["colour"]


def test_steady_uses_a_steadied_copy_and_gives_the_original_back(media):
    p = _project(media["shaky"])
    v = _video(p, "shaky.mp4")
    orig = v.media
    found = vfix.find_steady(p.copy(), [v.id], "Remove tremble")
    assert vfix.apply_steady(p, found, [v.id]) == (1, 0) and found["zoom"] >= 1.0
    m = p.media_of(v)
    assert m.name.endswith("(steady)") and os.path.isfile(m.path) and v.fixes["orig"] == orig
    assert _jitter(m.path) < _jitter(media["shaky"]) / 3            # (really steadier)
    assert vfix.state(p, [v.id])["steady"] == "Remove tremble"
    strong = vfix.find_steady(p.copy(), [v.id], "Smooth motion")     # (another strength: from the original file)
    vfix.apply_steady(p, strong, [v.id])
    assert v.fixes["steady"] == "Smooth motion" and v.fixes["orig"] == orig
    v.fixes["steady"] = "Strong"                                   # (a project from before Phase 90)
    assert vfix.state(p, [v.id])["steady"] == "Smooth motion"
    v.fixes["steady"] = "Smooth motion"
    assert sum(1 for x in p.media.values() if x.name.endswith("(steady)")) == 1   # (the unused copy left the bin)
    vfix.remove_steady(p, [v.id])
    assert v.media == orig and not v.fixes and not any(x.name.endswith("(steady)") for x in p.media.values())


def test_a_tripod_shot_is_not_steadied(media):
    p = _project(media["still"])
    v = _video(p, "still.mp4")
    found = vfix.find_steady(p.copy(), [v.id])
    assert not any(found["files"].values())
    assert vfix.apply_steady(p, found, [v.id]) == (0, 1) and v.media == p.clips[0].media and not v.fixes


def test_clear_voice_gives_back_the_effects_that_were_there(media):
    p = _project(media["talk"])
    s = _sound(p, "talk.mp4")
    p.set_afx([s.id], [{"type": "eq", "low": 3.0}])
    before = [dict(e) for e in s.afx]
    chains = vfix.find_voice(p.copy(), [_video(p, "talk.mp4").id])    # (the video clip picked: its sound)
    vfix.apply_voice(p, chains)
    kinds = [e["type"] for e in s.afx]
    assert {"denoise", "dehum", "limiter"} <= set(kinds) and vfix.state(p, [s.id])["voice"]
    vfix.remove_voice(p, [s.id])
    assert s.afx == before and not vfix.state(p, [s.id])["voice"]


def test_handheld_feel_on_another_style_and_off(media):
    p = _project(media["talk"])
    v = _video(p, "talk.mp4")
    v.keys["y"] = [[0.0, 0.1, "linear"], [4.0, -0.1, "linear"]]       # (a move of the user's own)
    mine = [list(k) for k in v.keys["y"]]
    vfix.apply_handheld(p, [v.id], "Walking")
    assert {"x", "y", "rotation"} <= set(v.keys) and v.props["scale"] > 1 and v.fixes["handheld"] == "Walking"
    vfix.apply_handheld(p, [v.id], "Action")                          # (another style replaces it – no stacking)
    s_action = v.props["scale"]
    assert v.fixes["handheld"] == "Action" and s_action == pytest.approx(1 * vquick.handheld_keys(
        v.inp, v.span(), "Action")["scale"], abs=1e-3)
    vfix.remove_handheld(p, [v.id])
    assert v.keys["y"] == mine and "x" not in v.keys and "rotation" not in v.keys
    assert "scale" not in v.props and not v.fixes


def test_cut_pauses_and_a_clip_without_speech(media):
    p = _project(media["talk"])
    d0 = p.duration()
    found = vfix.find_pauses(p.copy(), [_video(p, "talk.mp4").id])
    assert found["ranges"]
    cut = vfix.apply_pauses(p, found)
    assert cut > 1.0 and p.duration() == pytest.approx(d0 - cut, abs=0.1)
    music = _project(media["music"])                                  # (a steady tone: no pauses to cut)
    s = next(c for c in music.clips if music.track(c.track).kind == "audio")
    assert not vfix.find_pauses(music.copy(), [s.id])["ranges"]


def test_tall_follows_the_subject(media):
    p = _project(media["talk"])
    v = _video(p, "talk.mp4")
    tracks = vfix.find_tall(p.copy(), [v.id])
    assert vfix.apply_tall(p, tracks) == 1
    assert (p.width, p.height) == (1080, 1920) and v.fit == "fill"


def test_titles_have_nothing_to_fix(media):
    p = _project(media["talk"])
    gid = p.add_generated("title", {"text": "Hello"}, None, 0.0)
    st = vfix.state(p, [gid])
    assert st["pictures"] == st["sounds"] == 0
    with pytest.raises(vfix.FixError):
        vfix.find_colour(p.copy(), [gid])


def test_a_split_clip_keeps_its_fixes(media):
    p = _project(media["talk"])
    v = _video(p, "talk.mp4")
    vfix.apply_colour(p, {v.id: {"gain": [0.1, 0, 0, 0]}})
    new = p.split(2.0, [v.id])
    assert all(p.clip(i).fixes.get("colour") for i in new if p.track(p.clip(i).track).kind == "video")


def test_quick_edit_marks_its_fixes_for_the_editor(media, monkeypatch):
    monkeypatch.setattr(vquick.vauto, "find", lambda *a, **k: (_ for _ in ()).throw(vquick.vsmart.SmartError("x")))
    r = vquick.build([media["talk"]], "better", {"colour": True, "voice": True, "handheld": "Breathing"})
    p = r["project"]
    v = _video(p, "talk.mp4")
    st = vfix.state(p, [v.id])
    assert st["colour"] and st["voice"] and st["handheld"] == "Breathing"
    vfix.remove_handheld(p, [v.id])                                  # (and they come off in the Editor)
    assert not v.fixes.get("handheld")


# ------------------------------------------------------------------ the screen
def _until(app, cond, secs=180):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.03)
    return cond()


@pytest.fixture()
def editor(qapp_85, settings, media):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1150, 720)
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
    ed.timeline.set_selection({c.id})
    app.processEvents()
    return c


def test_the_buttons_fix_the_picked_clip_one_undo_each(qapp_85, editor):  # noqa: F811
    ed, F = editor, editor.fixes
    _pick(qapp_85, ed, "talk.mp4")
    assert ed.props.currentIndex() == 1 and F.isVisible()
    assert all(b.isEnabled() for b in F.buttons.values())
    n = len(ed.undo_stack)
    F.buttons["colour"].click()
    assert _until(qapp_85, lambda: not F.busy and F.buttons["colour"].isChecked())
    assert _video(ed.project, "talk.mp4").grade and len(ed.undo_stack) == n + 1
    assert "Colour & light" in ed.status.text()
    F.buttons["colour"].click()                                       # (click again: off)
    assert not F.buttons["colour"].isChecked() and not _video(ed.project, "talk.mp4").grade
    ed.undo()
    qapp_85.processEvents()
    assert F.buttons["colour"].isChecked() and _video(ed.project, "talk.mp4").grade
    F.buttons["voice"].click()
    assert _until(qapp_85, lambda: not F.busy and F.buttons["voice"].isChecked())
    F.buttons["handheld"].click()
    assert F.buttons["handheld"].isChecked() and F.buttons["handheld"].text() == "Handheld – breathing"
    walking = [a for a in F.buttons["handheld"].menu().actions() if a.text() == "Walking"][0]
    walking.trigger()
    assert _video(ed.project, "talk.mp4").fixes["handheld"] == "Walking"
    d0 = ed.project.duration()
    F.buttons["pauses"].click()
    assert _until(qapp_85, lambda: not F.busy and ed.project.duration() < d0 - 1)
    assert "pauses" in ed.status.text()


def test_steady_from_the_button_and_stop(qapp_85, editor):  # noqa: F811
    ed, F = editor, editor.fixes
    cid = _pick(qapp_85, ed, "shaky.mp4").id
    label = lambda: ed.project.media_of(ed.project.clip(cid)).name  # noqa: E731
    assert not F.buttons["voice"].isEnabled() and not F.buttons["pauses"].isEnabled()   # (no sound in it)
    F.buttons["steady"].click()
    assert F.busy and F.prog_row.isVisible() and not F.buttons["colour"].isEnabled()
    assert _until(qapp_85, lambda: not F.busy and F.buttons["steady"].isChecked())
    assert label().endswith("(steady)")
    assert F.buttons["steady"].text() == "Steady – tremble"
    F.buttons["steady"].click()
    assert not F.buttons["steady"].isChecked()
    assert not label().endswith("(steady)")
    # a long job stopped: nothing changes
    strong = [a for a in F.buttons["steady"].menu().actions() if a.text() == "Smooth motion"][0]
    before = ed.project.to_dict()
    F.run("tall")
    F.stop()
    assert _until(qapp_85, lambda: not F.busy, 120)
    if "Stopped" in ed.status.text():
        assert ed.project.to_dict() == before
    assert strong.text() == "Smooth motion"


def test_the_smart_tools_are_in_sight(qapp_85, editor):  # noqa: F811
    from PySide6.QtWidgets import QToolButton            # (30 Dec 2026: one look for every button of the panel – they were links)
    ed = editor
    _pick(qapp_85, ed, "talk.mp4")
    links = {b.text(): b for b in ed.fixes.findChildren(QToolButton)}
    assert {"Remove “um”s…", "Captions…", "No-voice parts…", "Scene cuts…"} <= set(links)
    links["Scene cuts…"].click()
    qapp_85.processEvents()
    assert ed._smart_dialog.isVisible() and "scene" in ed._smart_dialog.windowTitle().lower()
    ed._smart_dialog.reject()
    ed.timeline.set_selection(set())                                 # nothing picked: the whole-video tools
    qapp_85.processEvents()
    assert ed.props.currentIndex() == 0 and ed.proj_smart.isVisible()
    whole = {b.text(): b for b in ed.proj_smart.findChildren(QToolButton)}
    whole["Talk → Short…"].click()
    qapp_85.processEvents()
    assert ed._smart_dialog.isVisible() and len(ed.timeline.selected) == len(ed.project.clips)
    ed._smart_dialog.reject()


def test_the_editor_fits_a_laptop_screen(qapp_85, settings):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.show()
    qapp_85.processEvents()
    # 1366 wide minus the side bar and the margins: the editor has about 1120
    assert ed.minimumSizeHint().width() <= 1100
    ed.resize(1100, 640)
    for _ in range(5):
        qapp_85.processEvents()
    assert ed.trans_bar.compact and ed.trans_more.isVisible()          # (the less used buttons in ⋯)
    assert ed.props.width() >= 352
    inner = ed.props.widget(1).widget()
    assert inner.minimumSizeHint().width() <= ed.props.widget(1).viewport().width() + 2   # (nothing cut off)
    ed.resize(1900, 1000)
    for _ in range(5):
        qapp_85.processEvents()
    assert not ed.tl_bar.compact
    ed.close()
