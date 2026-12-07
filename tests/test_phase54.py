"""Phase 54: the video editor's transitions (cross-dissolve, dips, wipes, push, cover, iris, clock, zoom, blinds),
sound cross-fades and fade handles, and generated clips – titles, lower thirds, shapes, colour mattes – painted by
the compositor (the monitor and the export alike), with the screen driven like a user."""
import os
import subprocess
import time

import pytest

from udp import vcomp
from udp import vedit as ve
from udp import vtitles
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


def _make(path, colour="red", seconds=4, size="320x180", rate=25, tone=None):
    args = [ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s={size}:r={rate}:d={seconds}"]
    if tone:
        args += ["-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}", "-shortest", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True)
    return str(path)


def _tone(path, tone, seconds):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}",
                    str(path)], check=True)
    return str(path)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m54")
    return {"red": _make(d / "red.mp4", "red", 6, tone=440), "blue": _make(d / "blue.mp4", "blue", 6, tone=880),
            "green": _make(d / "green.mp4", "green", 6), "a440": _tone(d / "a440.wav", 440, 6),
            "a880": _tone(d / "a880.wav", 880, 6), "dir": str(d)}


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _px(img, x, y):
    from PySide6.QtGui import QColor
    c = QColor(img.pixel(int(x), int(y)))
    return c.red(), c.green(), c.blue()


def _is(rgb, want, tol=45):
    return all(abs(a - b) <= tol for a, b in zip(rgb, want))


def _cut(media):
    """red 0–4 s then blue 4–8 s on V1 (blue starts 1 s into its file, so both have frames to spare)."""
    p = ve.Project.new()
    red, blue = p.add_media(media["red"]), p.add_media(media["blue"])
    v1 = p.tracks_of("video")[-1]
    r = p.place(red.id, v1.id, 0, dur=4)[0]
    b = p.place(blue.id, v1.id, 4, inp=1.0, dur=4)[0]
    return p, r, b, v1


# ------------------------------------------------------------------ the model
def test_transitions_on_the_cut_and_the_linked_sound(media):
    p, r, b, v1 = _cut(media)
    assert p.trans_span(p.clip(b)) is None and p.track_items(v1.id, 3.9) == [(p.clip(r), None)]
    p.set_transition([b], {"type": "wipe", "dur": 2, "dir": "up", "soft": 0.4})
    c = p.clip(b)
    assert c.trans == {"type": "wipe", "dur": 2.0, "dir": "up", "soft": 0.4, "ease": "smooth"}
    assert p.trans_span(c) == (3.0, 5.0, p.clip(r))                       # (centred on the cut)
    items = p.track_items(v1.id, 3.5)
    assert items[0] == (p.clip(r), None) and items[1][0] is c and abs(items[1][1][0] - 0.25) < 1e-9
    assert p.track_items(v1.id, 4.5)[1][1][0] == 0.75 and len(p.track_items(v1.id, 5.5)) == 1
    snd = [x for x in p.clips if p.track(x.track).kind == "audio" and x.link == c.link]
    assert snd and snd[0].trans == {"type": "crossfade", "dur": 2.0}         # (its sound cross-fades too)
    assert p.needs_layering() and "pipe:0" in ve.export_plan(p, os.path.join(media["dir"], "x.mp4"),
                                                              piped=True)[0]
    p.set_transition([b], {"type": "dissolve", "dur": 30})                 # (no longer than the clips)
    assert p.trans_span(p.clip(b)) == (2.0, 6.0, p.clip(r))
    assert p.cut_near(v1.id, 4.3, 0.5).id == b and p.cut_near(v1.id, 5.0, 0.5) is None
    # nothing before it: it comes in from its start
    p.trim(r, "out", 3.0)
    sp = p.trans_span(p.clip(b))
    assert sp[2] is None and sp[0] == 4.0 and sp[1] == 8.0
    assert p.track_items(v1.id, 4.5)[0] == (None, None)
    # taking it away; a cut keeps the transition on the left piece only
    p.set_transition([b], None)
    assert not p.clip(b).trans and not snd[0].trans
    p.set_transition([b], {"type": "push"})
    right = [i for i in p.split(6.0, [b]) if p.track(p.clip(i).track).kind == "video"][0]
    assert p.clip(b).trans and not p.clip(right).trans
    d = p.to_dict()
    d["clips"][0]["trans"] = {"type": "explode", "dur": "x"}
    q = ve.Project.from_dict(d)
    assert q.clips[0].trans["type"] == "dissolve" and q.clips[0].trans["dur"] == 1.0


def test_sound_crossfades_use_the_files_spare_sound_and_fades(media):
    p = ve.Project.new()
    a, b = p.add_media(media["a440"]), p.add_media(media["a880"])
    a1 = p.tracks_of("audio")[0]
    ca = p.place(a.id, a1.id, 0, dur=4)[0]                 # (2 s of the file left after it)
    cb = p.place(b.id, a1.id, 4, inp=0.2, dur=4)[0]        # (only 0.2 s before it)
    p.set_transition([cb], {"dur": 1.0})
    assert p.clip(cb).trans == {"type": "crossfade", "dur": 1.0}
    spans = {s["clip"].id: s for s in p.audio_spans(a1.id)}
    sa, sb = spans[ca], spans[cb]
    assert sa["e"] == 4.5 and sa["fades"] == [(3.5, 4.5, "out", "qsin")]   # (plays on half a second, fading)
    assert abs(sb["s"] - 3.8) < 1e-9 and sb["src"] == 0.0 and sb["fades"] == [(sb["s"], 4.5, "in", "qsin")]
    p.set_fades([ca], fade_in=0.8)
    p.set_fades([cb], fade_out=99)
    spans = {s["clip"].id: s for s in p.audio_spans(a1.id)}
    assert (0.0, 0.8, "in", "lin") in spans[ca]["fades"] and spans[cb]["fades"][-1] == (4.0, 8.0, "out", "lin")
    with pytest.raises(ve.EditError):
        p.set_fades([], fade_in=1)
    # the preview: the two clips on separate cut lists ("lanes"), fades as volume curves
    prev = ve.build_preview(p, os.path.join(media["dir"], "pv"), picture=False)
    assert len(prev.audio) == 2 and all(x[1] == a1.id for x in prev.audio)
    assert any("sin(PI/2*" in x[2] for x in prev.audio)
    f = ve.mix_filter(prev, {prev.audio[0][0]: 2, prev.audio[1][0]: 3}, 320, 180, 25)
    assert "amix=inputs=2" in f and f.endswith("[ao]")
    # the export: no silence at the cut, the fade-in quiet at first
    out = ve.export(p, os.path.join(media["dir"], "xf.wav"), preset="wav")
    import numpy as np
    raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", out, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.int16).astype(float) / 32768

    def rms(t0, t1):
        return float(np.sqrt(np.mean(x[int(t0 * 8000):int(t1 * 8000)] ** 2)))
    full = rms(2.0, 2.5)                                                   # (one tone at full volume)
    assert full > 0.05 and rms(3.9, 4.1) > 0.6 * full                       # (no dip at the cut)
    assert rms(0.0, 0.1) < 0.3 * rms(2.0, 2.5)                             # (the fade-in)
    assert rms(7.85, 8.0) < 0.3 * rms(5.0, 5.5)                            # (the long fade-out)
    zone = ve.export(p, os.path.join(media["dir"], "zone.wav"), preset="wav", zone=(4.0, 6.0))
    assert os.path.getsize(zone) > 1000                                    # (a zone that starts inside a fade)


def test_generated_clips_need_no_file_and_sit_above_the_pictures(media, tmp_path):
    p, r, b, v1 = _cut(media)
    kind, g = vtitles.preset("lower_third")
    tid = p.add_generated(kind, g, None, 1.0)
    t = p.clip(tid)
    assert p.track(t.track).name == "V2" and t.dur == ve.IMAGE_SECONDS and t.gen["layout"] == "lower_third"
    second = p.add_generated(*vtitles.preset("circle"), None, 1.0)
    assert p.track(p.clip(second).track).name == "V3"                      # (V2 was taken: a new track on top)
    m = p.media_of(t)
    assert m.generated and m.still and not p.missing() and ve._playable(p) is p
    p.trim(tid, "out", 20.0)                                              # (as long as you like)
    assert p.clip(tid).end == 20.0
    p.set_gen([tid], {"text": "Ada Lovelace", "text2": None})
    assert p.clip(tid).gen["text"] == "Ada Lovelace" and "text2" not in p.clip(tid).gen
    with pytest.raises(ve.EditError):
        p.set_gen([r], {"text": "x"})
    path = ve.save(p, str(tmp_path / "g.udpvideo"))
    q = ve.load(path)
    assert q.clip(tid).gen["text"] == "Ada Lovelace" and q.media_of(q.clip(tid)).generated
    otio = ve.to_otio(q)
    refs = [ch["media_references"]["DEFAULT_MEDIA"] for tr in otio["tracks"]["children"]
            for ch in tr["children"] if ch["OTIO_SCHEMA"] == "Clip.2"]
    assert any(r_["OTIO_SCHEMA"] == "GeneratorReference.1" and r_["generator_kind"] == "title" for r_ in refs)
    try:
        import opentimelineio as otio_mod
    except ImportError:
        return
    import json
    p.set_transition([b], {"type": "dissolve", "dur": 1})
    otio_mod.adapters.read_from_string(json.dumps(ve.to_otio(p)), "otio_json")


# ------------------------------------------------------------------ painting
def test_titles_shapes_and_colours_paint_with_their_animation(qapp):
    W, H = 640, 360
    img = vtitles.render("title", {"text": "HELLO", "anchor": "cc", "size": 0.2, "shadow": False}, W, H, 2.0, 5.0)

    def ink(im, box=None):
        x0, y0, x1, y1 = box or (0, 0, im.width(), im.height())
        return sum(1 for x in range(x0, x1, 4) for y in range(y0, y1, 4) if (im.pixel(x, y) >> 24) & 0xFF > 128)
    assert ink(img, (200, 140, 440, 220)) > 40 and ink(img, (0, 0, 120, 60)) == 0          # (centred)
    assert ink(vtitles.render("title", {"text": "HELLO", "anchor": "cc", "size": 0.2}, W, H, 0.0, 5.0)) == 0
    half = vtitles.render("title", {"text": "HELLO WORLD", "size": 0.2, "in": "typewriter", "in_dur": 2.0,
                                    "shadow": False}, W, H, 1.0, 5.0)
    full = vtitles.render("title", {"text": "HELLO WORLD", "size": 0.2, "in": "typewriter", "in_dur": 2.0,
                                    "shadow": False}, W, H, 3.0, 5.0)
    assert 0 < ink(half) < 0.8 * ink(full)
    lt = vtitles.render("title", vtitles.preset("lower_third")[1], W, H, 2.0, 5.0)
    assert ink(lt, (0, 250, 320, 360)) > 30 and ink(lt, (320, 0, 640, 200)) == 0         # (bottom left)
    sh = vtitles.render("shape", {"shape": "ellipse", "w": 0.5, "h": 0.5, "fill": "#ff0000"}, W, H)
    assert _is(_px(sh, 320, 180), (255, 0, 0)) and (sh.pixel(5, 5) >> 24) == 0
    grad = vtitles.render("color", {"color": "#000000", "color2": "#ffffff", "angle": 0}, W, H)
    assert _px(grad, 2, 180)[0] < 30 and _px(grad, 637, 180)[0] > 225
    assert vtitles.anim_key("title", {"in": "fade", "in_dur": 0.5}, 0.2, 5, 25) == 5
    assert vtitles.anim_key("title", {"in": "fade", "in_dur": 0.5, "out": "none"}, 2.0, 5, 25) is None


@pytest.mark.parametrize("kind,checks", [
    ("dissolve", [((160, 90), (128, 0, 128))]),
    ("dip_black", [((160, 90), (0, 0, 0))]),
    ("dip_white", [((160, 90), (255, 255, 255))]),
    ("wipe", [((40, 90), (255, 0, 0)), ((280, 90), (0, 0, 255))]),
    ("push", [((40, 90), (255, 0, 0)), ((280, 90), (0, 0, 255))]),
    ("cover", [((40, 90), (255, 0, 0)), ((280, 90), (0, 0, 255))]),
    ("iris", [((160, 90), (0, 0, 255)), ((5, 5), (255, 0, 0))]),
    ("clock", [((240, 90), (0, 0, 255)), ((80, 90), (255, 0, 0))]),
    ("zoom", [((160, 90), (128, 0, 128))]),
    ("blinds", []),
])
def test_every_transition_paints_halfway(media, qapp, kind, checks):
    p, r, b, v1 = _cut(media)
    p.set_transition([b], {"type": kind, "dur": 2.0, "dir": "left", "soft": 0.05})
    comp = vcomp.Compositor()
    img = comp.render(p, 4.0, 320, 180)                       # (halfway)
    for (x, y), want in checks:
        assert _is(_px(img, x, y), want, 60), (kind, x, y, _px(img, x, y))
    if kind == "blinds":
        cols = {_is(_px(img, x, 90), (255, 0, 0), 60) for x in range(0, 320, 5)}
        assert cols == {True, False}                          # (bars of both)
    before, after = comp.render(p, 2.9, 320, 180), comp.render(p, 5.1, 320, 180)
    assert _is(_px(before, 160, 90), (255, 0, 0)) and _is(_px(after, 160, 90), (0, 0, 255))
    comp.close()


def test_a_transition_from_nothing_comes_in_over_the_track_below(media, qapp):
    p = ve.Project.new()
    g, r = p.add_media(media["green"]), p.add_media(media["red"])
    v2, v1 = p.tracks_of("video")
    p.place(g.id, v1.id, 0)
    c = p.place(r.id, v2.id, 2, dur=2)[0]
    p.set_transition([c], {"type": "dissolve", "dur": 1.0, "ease": "linear"})
    comp = vcomp.Compositor()
    mid = _px(comp.render(p, 2.5, 320, 180), 160, 90)
    assert 90 < mid[0] < 170 and 60 < mid[1] < 140                       # (half red over green)
    assert _is(_px(comp.render(p, 3.5, 320, 180), 160, 90), (255, 0, 0))


def test_export_with_transition_title_and_crossfade_matches_the_preview(media, tmp_path, qapp):
    import av
    import numpy as np
    p, r, b, v1 = _cut(media)
    p.set_transition([b], {"type": "iris", "dur": 1.6, "soft": 0.2})
    p.add_generated(*vtitles.preset("caption"), None, 0.5, 6.0)
    out = ve.export(p, str(tmp_path / "t.mp4"), preset="mp4_h264", quality="high")
    comp = vcomp.Compositor()
    with av.open(out) as c:
        frames = {round(f.time * 25): f.to_ndarray(format="rgb24") for f in c.decode(c.streams.video[0])}
    for k in (10, 95, 100, 110, 150):
        ref = comp.render(p, k / 25, 320, 180, best=True).convertToFormat(
            __import__("PySide6.QtGui", fromlist=["QImage"]).QImage.Format_RGB888)
        arr = np.frombuffer(ref.constBits(), np.uint8).reshape(180, ref.bytesPerLine())[:, :960].reshape(180, 320, 3)
        diff = np.abs(arr.astype(int) - frames[k].astype(int)).mean()
        assert diff < 6, (k, diff)


# ------------------------------------------------------------------ the screen
def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _until(app, cond, secs=20):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        _pump(app, 0.05)
    return cond()


@pytest.fixture()
def editor(qapp, settings, media):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 860)
    ed.show()
    _pump(qapp, 0.2)
    ed.import_files([media["red"], media["blue"]])
    assert _until(qapp, lambda: ed.bin.count() == 2)
    p = ed.project
    red = next(m for m in p.media.values() if m.path == media["red"])
    blue = next(m for m in p.media.values() if m.path == media["blue"])
    v1 = p.tracks_of("video")[-1]
    ed.place_media([red.id], v1.id, 0)
    ed.place_media([blue.id], v1.id, 6)
    ed.timeline.fit()
    yield ed
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def _clip(ed, path_end, kind="video"):
    return next(c for c in ed.project.clips if ed.project.track(c.track).kind == kind and
                ed.project.media_of(c).path.endswith(path_end))


def test_effects_lists_drag_a_transition_and_double_click_a_title(qapp, editor):
    from PySide6.QtCore import QMimeData, QPointF, Qt
    from PySide6.QtGui import QDragMoveEvent, QDropEvent
    from udp.gui.video_editor import MIME_GEN, MIME_TRANS
    ed = editor
    tl = ed.timeline
    assert list(ed.library.pages) == ["media", "transitions", "effects", "titles", "music"]   # (Phase 89: a rail)
    assert ed.trans_list.count() == len(ve.TRANSITIONS) and ed.gen_list.count() == len(vtitles.PRESETS)
    b = _clip(ed, "blue.mp4")
    # drag "Clock wipe" onto the cut at 6 s on V1
    md = QMimeData()
    md.setData(MIME_TRANS, b"clock")
    y = next(top + th / 2 for tr, top, th in tl.rows() if tr.id == b.track)
    pos = QPointF(tl.x(6.0) + 3, y)
    tl.dragMoveEvent(QDragMoveEvent(pos.toPoint(), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
    assert tl.drop_trans == (b.track, b.id)
    tl.dropEvent(QDropEvent(pos, Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
    c = ed.project.clip(b.id)
    assert c.trans["type"] == "clock" and tl.selected == {b.id}
    snd = _clip(ed, "blue.mp4", "audio")
    assert snd.trans["type"] == "crossfade"                                  # (its sound too)
    tl.viewport().grab()
    # drag a title onto V2 at 1 s
    md2 = QMimeData()
    md2.setData(MIME_GEN, b"big")
    v2 = ed.project.tracks_of("video")[0]
    y2 = next(top + th / 2 for tr, top, th in tl.rows() if tr.id == v2.id)
    pos2 = QPointF(tl.x(1.0), y2)
    tl.dragMoveEvent(QDragMoveEvent(pos2.toPoint(), Qt.CopyAction, md2, Qt.LeftButton, Qt.NoModifier))
    tl.dropEvent(QDropEvent(pos2, Qt.CopyAction, md2, Qt.LeftButton, Qt.NoModifier))
    t = next(x for x in ed.project.clips if ed.project.media_of(x).kind == "title")
    assert t.track == v2.id and abs(t.start - 1.0) < 0.2 and t.gen["size"] == 0.14
    # double-click "Lower third" in the list: at the playhead, above the pictures, its words ready to type
    ed.set_playhead(3.0)
    it = next(ed.gen_list.item(i) for i in range(ed.gen_list.count()) if
              ed.gen_list.item(i).data(Qt.UserRole) == "lower_third")
    ed.gen_list.itemDoubleClicked.emit(it)
    lt = next(x for x in ed.project.clips if x.gen.get("layout") == "lower_third")
    assert abs(lt.start - 3.0) < 1e-6 and ed.timeline.selected == {lt.id}
    assert ed.gen_box.isVisible() and ed.gen_widgets["title"]["text"].toPlainText() == "Name Surname"
    assert ed.bin.count() == 2                                              # (titles aren't files)


def test_title_inspector_transition_box_fades_and_keys(qapp, editor):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    ed = editor
    ed.set_playhead(2.0)
    ed.add_generator("title", None, None)
    t = next(x for x in ed.project.clips if ed.project.media_of(x).kind == "title")
    ws = ed.gen_widgets["title"]
    n = len(ed.undo_stack)
    ws["text"].setPlainText("Hello\nworld")                              # (typed: kept after a pause)
    ws["size"].setValue(12.0)
    assert ed.monitor.override is not None
    assert _until(qapp, lambda: len(ed.undo_stack) == n + 1, 3)
    c = ed.project.clip(t.id)
    assert c.gen["text"] == "Hello\nworld" and abs(c.gen["size"] - 0.12) < 1e-9
    ws["box"].setChecked(True)                                          # (ticks: at once)
    assert ed.project.clip(t.id).gen["box"] is True
    i = ws["in"].findData("slide_up")
    ws["in"].setCurrentIndex(i)
    ws["in"].activated.emit(i)
    assert ed.project.clip(t.id).gen["in"] == "slide_up"
    ws["color"].chosen.emit("#ff0000")
    assert ed.project.clip(t.id).gen["color"] == "#ff0000"
    ed.undo()
    assert ed.project.clip(t.id).gen.get("color", "#ffffff") != "#ff0000"
    # the monitor: a double-click on the title gives its words the keyboard
    ed.set_playhead(3.0)
    for _ in range(3):
        _pump(qapp, 0.1)
        ed.monitor.wait_idle()
    cv = ed.monitor.canvas
    L = cv.current_layer()
    assert L is not None and L.clip.id == t.id
    ctr = cv.to_view(L.cx, L.cy)
    ed.timeline.setFocus()
    QTest.mouseDClick(cv, Qt.LeftButton, Qt.NoModifier, ctr.toPoint())
    _pump(qapp, 0.1)
    assert ws["text"].hasFocus() or qapp.focusWidget() is ws["text"]
    # the transition box on the blue clip
    b = _clip(ed, "blue.mp4")
    ed.timeline.set_selection({b.id})
    ed.open_section("transition")                                         # (Phase 89: the section folds – open it)
    assert ed.trans_box.isVisible() and ed.t_type.currentData() == ""
    i = ed.t_type.findData("push")
    ed.t_type.setCurrentIndex(i)
    ed.t_type.activated.emit(i)
    assert ed.project.clip(b.id).trans["type"] == "push" and ed.t_dir.isEnabled()
    ed.t_dur.setValue(2.5)
    assert ed.project.clip(b.id).trans["dur"] == 2.5
    assert "centred on the cut" in ed.t_note.text()
    ed.t_type.setCurrentIndex(0)
    ed.t_type.activated.emit(0)
    assert not ed.project.clip(b.id).trans
    # Ctrl+D with nothing selected: a cross-dissolve at the cut nearest the playhead
    ed.timeline.set_selection(set())
    ed.set_playhead(6.4)
    ed.timeline.setFocus()
    QTest.keyClick(ed.timeline, Qt.Key_D, Qt.ControlModifier)
    assert ed.project.clip(b.id).trans["type"] == "dissolve"
    # sound fades on an audio clip
    snd = _clip(ed, "red.mp4", "audio")
    ed.timeline.set_selection({snd.id})
    ed.open_section("sound")                                         # (Phase 89: the section folds – open it)
    assert ed.fades_box.isVisible() and not ed.gen_box.isVisible()
    ed.f_in.setValue(1.5)
    ed.f_out.setValue(0.5)
    s2 = ed.project.clip(snd.id)
    assert s2.fade_in == 1.5 and s2.fade_out == 0.5
    ed.timeline.viewport().grab()
    d = os.environ.get("UDP_SHOTS")
    if d:
        ed.timeline.set_selection({t.id})
        ed.set_playhead(3.0)
        _pump(qapp, 0.3)
        ed.monitor.wait_idle()
        _pump(qapp, 0.2)
        ed.grab().save(os.path.join(d, "54_editor.png"))
