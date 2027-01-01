"""Phase 84 – Video & Audio checked like a user: the colour window no longer turns black, a white colour no longer
looks like an empty box, a picked clip (a title) shows in the monitor, "Remove the parts with no voice" never cuts a
whole clip away, a track removed meanwhile can't open its effects."""
import os
import subprocess

import pytest

from udp import vcomp
from udp.tools import ffmpeg_exe

from .test_phase54 import _make, _pump, _until, qapp  # noqa: F401  (qapp: the shared Qt fixture)

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m84")
    tone = d / "tone.mp4"                              # a picture with a steady tone – no voice anywhere
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=12",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=12", "-shortest", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(tone)], check=True)
    return {"red": _make(d / "red.mp4", "red", 12, tone=440), "tone": str(tone)}


@pytest.fixture()
def editor(qapp, settings, media):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 860)
    ed.show()
    _pump(qapp, 0.2)
    ed.import_files([media["red"], media["tone"]])
    assert _until(qapp, lambda: ed.bin.count() == 2, 120)     # (28 Dec 2026: reading two files took over 20 s on a busy PC)
    red = next(m for m in ed.project.media.values() if m.path == media["red"])
    ed.place_media([red.id], ed.project.tracks_of("video")[-1].id, 0)
    ed.timeline.fit()
    yield ed
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


# ------------------------------------------------------------------ colours
def test_the_colour_window_keeps_its_normal_look(qapp, monkeypatch):  # noqa: F811
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog, QLabel, QWidget
    from udp.gui.video_editor import ColourButton
    host = QWidget()
    b = ColourButton(host)
    b.set_colour("#000000")
    assert b.styleSheet().startswith("ColourButton {") and "background" not in b.styleSheet()
    # (a widget inside the button – like the colour window was – is no longer painted black)
    inner = QLabel("Basic colors", b)
    inner.resize(120, 30)
    img = inner.grab().toImage()
    assert QColor(img.pixel(60, 15)).lightness() > 150
    opened = []
    monkeypatch.setattr(QColorDialog, "getColor", staticmethod(lambda c, parent, title: opened.append(parent)
                                                               or QColor("#ff8800")))
    got = []
    b.chosen.connect(got.append)
    b.click()
    assert opened == [host] and got == ["#ff8800"] and b.text() == "#ff8800"


def test_a_white_colour_shows_as_white_with_its_code(qapp):  # noqa: F811
    from udp.gui.video_editor import ColourButton
    b = ColourButton()
    b.set_colour("#FFFFFF")
    assert b.text() == "#ffffff" and not b.icon().isNull()
    img = b.icon().pixmap(16, 16).toImage()
    assert img.pixelColor(8, 8).name() == "#ffffff" and img.pixelColor(8, 8).alpha() == 255
    b.set_colour("not a colour")
    assert b.text() == "#000000"


def test_title_colours_in_the_panel_show_their_codes(qapp, editor):  # noqa: F811
    ed = editor
    ed.add_generator("big", None, 1.0)
    _pump(qapp, 0.4)
    w = ed.gen_widgets["title"]
    assert w["color"].text() == "#ffffff" and w["outline_color"].text() == "#000000"


# ------------------------------------------------------------------ the picked clip shows in the monitor
def _white(img):
    from PySide6.QtGui import QColor
    return sum(1 for y in range(0, img.height(), 3) for x in range(0, img.width(), 3)
               if min(QColor(img.pixel(x, y)).getRgb()[:3]) > 235)


def test_picking_a_title_away_from_the_playhead_shows_it(qapp, editor):  # noqa: F811
    ed = editor
    ed.add_generator("big", None, 8.0)
    _pump(qapp, 0.3)
    title = next(c for c in ed.project.clips if ed.project.media_of(c).generated)
    ed.timeline.set_selection(set())
    ed.set_playhead(0.0)
    _pump(qapp, 0.5)
    assert _until(qapp, lambda: ed.monitor.canvas.img is not None)
    assert _white(ed.monitor.canvas.img) < 10                      # (red picture, no title at 0 s)
    ed.timeline.set_selection({title.id})                          # (the user clicks the title on the timeline)
    assert title.start + 0.3 < ed.playhead < title.end           # (once it has come in – the pop takes 0.5 s)
    n = ed.monitor.rendered
    assert _until(qapp, lambda: ed.monitor.rendered > n and _white(ed.monitor.canvas.img) > 30, 10)


def test_a_clip_already_under_the_playhead_stays_put(qapp, editor):  # noqa: F811
    ed = editor
    red = next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video")
    ed.set_playhead(5.0)
    ed.timeline.set_selection({red.id})
    assert ed.playhead == pytest.approx(5.0)
    ed.add_generator("title", None, 9.0)
    _pump(qapp, 0.2)
    t = next(c for c in ed.project.clips if ed.project.media_of(c).generated)
    ed.timeline.set_selection(set())
    ed.set_playhead(1.0)
    ed.monitor.playing = lambda: True                               # (while it plays, picking doesn't jump)
    ed.timeline.set_selection({t.id})
    assert ed.playhead == pytest.approx(1.0)


# ------------------------------------------------------------------ smart tools never empty the timeline
def test_no_voice_in_a_clip_cuts_nothing(qapp, editor):  # noqa: F811
    from udp.gui import video_editor as gv
    ed = editor
    tone = next(m for m in ed.project.media.values() if m.path.endswith("tone.mp4"))
    ed.place_media([tone.id], ed.project.tracks_of("video")[-1].id, 12.0)
    c = next(c for c in ed.project.clips if ed.project.media_of(c).id == tone.id and
             ed.project.track(c.track).kind == "video")
    o = {"min_len": 0.5, "pad": 0.15}
    from udp import vsmart
    try:
        res = gv.smart_find("novoice", ed.project.copy(), [c.id], o, lambda *a: None, None)
    except vsmart.SmartError as e:                                 # (no voice finder in this Python)
        pytest.skip(str(e))
    assert res["ok"] is False and "No voice was heard" in res["summary"]
    res = gv.smart_find("quiet", ed.project.copy(), [c.id], {"thr": 20.0, "min_len": 0.5, "pad": 0.1},
                        lambda *a: None, None)
    assert res["ok"] is False and "would remove all of it" in res["summary"]
    n = len(ed.project.clips)
    res = gv.smart_find("quiet", ed.project.copy(), [c.id], {"thr": None, "min_len": 0.5, "pad": 0.1},
                        lambda *a: None, None)
    assert len(ed.project.clips) == n                              # (finding never changes the timeline)


def test_effects_of_a_track_that_was_removed(qapp, editor):  # noqa: F811
    ed = editor
    assert ed.track_effects("no-such-track") is None
    assert "isn't there any more" in ed.status.text()
    a1 = ed.project.tracks_of("audio")[0].id
    dlg = ed.track_effects(a1)
    assert dlg is not None
    dlg.close()
