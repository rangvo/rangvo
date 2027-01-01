"""30 Dec 2026 – the Colour page he chose: the controls right of a big picture or below it (kept), one key for a big
picture, sliders with numbers, Auto, clip / group / whole film, one colour by a click. Real clicks and drags."""
import numpy as np
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from tests.test_phase85 import media, qapp_85  # noqa: E402,F401
from tests.test_phase89 import _pick, editor  # noqa: E402,F401


def _colour(app, ed, w=1254, h=614):
    v = _pick(app, ed, "talk.mp4")
    ed.window().resize(w, h)
    ed.show_workspace("colour")
    for _ in range(5):
        app.processEvents()
    return v


def _drag(slider, dx):
    from PySide6.QtWidgets import QStyle, QStyleOptionSlider
    o = QStyleOptionSlider()
    slider.initStyleOption(o)
    a = slider.style().subControlRect(QStyle.CC_Slider, o, QStyle.SC_SliderHandle, slider).center()
    QTest.mousePress(slider, Qt.LeftButton, Qt.NoModifier, a)
    for i in range(1, 6):
        QTest.mouseMove(slider, a + QPoint(dx * i // 5, 0))
    QTest.mouseRelease(slider, Qt.LeftButton, Qt.NoModifier, a + QPoint(dx, 0))


def test_starts_right_of_the_picture_and_every_heading_is_in_sight(qapp_85, editor):  # noqa: F811
    ed = editor
    _colour(qapp_85, ed)
    assert ed.colour_place() == "right" and ed.right_stack.isVisible()
    assert not ed.left_stack.isVisible() and not ed.bottom_stack.isVisible() and not ed.scopes.isVisible()
    assert ed.colour_clips.isVisible() and ed.colour_clips.y() > ed.trans_bar.y()
    port = ed.colour_side_scroll.viewport()
    for w in [*ed.g_rows.values(), *(p.head for p in ed.colour_parts[1:]), ed.colour_reset,
              ed.auto_b, ed.scope_box, ed.one_colour.pick_b]:
        r = w.rect()
        assert port.rect().contains(w.mapTo(port, r.topLeft())) and port.rect().contains(w.mapTo(port, r.bottomRight()))
    QTest.mouseClick(ed.colour_parts[3].head, Qt.LeftButton)
    assert ed.g_wheels["lift"].isVisible()


def test_the_place_is_kept_and_its_open_parts_too(qapp_85, editor):  # noqa: F811
    ed = editor
    _colour(qapp_85, ed)
    small = ed.monitor.height()
    ed.colour_parts[4].open(True)
    ed.place_acts["below"].trigger()
    qapp_85.processEvents()
    assert ed.s.editor_colour_place == "below" and ed.bottom_stack.isVisible() and not ed.right_stack.isVisible()
    assert ed.left_stack.currentWidget() is ed.colour_clips and ed.monitor.height() < small
    tabs = ed.colour_dock.tab_b                              # (a low window: one part at a time, a tab for each)
    assert ed.colour_dock.tabs.isVisible() and ed.g_rows["tint"].isVisible() and not ed.g_curve.isVisible()
    for b, w in zip(tabs, (ed.g_rows["tint"], ed.one_colour.pick_b, ed.g_look, ed.g_wheels["gain"], ed.g_curve)):
        QTest.mouseClick(b, Qt.LeftButton)
        assert w.isVisible() and ed.auto_b.isVisible() and ed.scope_box.isVisible() and ed.colour_reset.isVisible()
    ed.window().resize(1500, 1000)                           # (room: all of them side by side)
    for _ in range(5):
        qapp_85.processEvents()
    assert not ed.colour_dock.tabs.isVisible()
    assert all(w.isVisible() for w in (ed.g_rows["tint"], ed.g_look, ed.g_wheels["gain"], ed.g_curve, ed.colour_reset))
    ed.show_workspace("edit")
    assert ed.colour_box.parentWidget() is ed.colour_page and ed.bottom_stack.currentIndex() == 0
    ed.show_workspace("colour")
    assert ed.colour_place() == "below"
    ed.place_acts["right"].trigger()
    assert [p.is_open() for p in ed.colour_parts[1:]] == [True, False, False, True]
    from udp import config
    assert config.load().editor_colour_place == "right"


def test_big_picture_and_back(qapp_85, editor):  # noqa: F811
    ed = editor
    _colour(qapp_85, ed)
    before, sizes = ed.monitor.size(), ed.top_split.sizes()
    ed.monitor.setFocus()
    QTest.mouseClick(ed.big_b, Qt.LeftButton)
    qapp_85.processEvents()
    assert ed.big and not ed.right_stack.isVisible() and not ed.colour_clips.isVisible()
    assert ed.monitor.width() > before.width() and ed.monitor.height() > before.height()
    QTest.mouseClick(ed.big_b, Qt.LeftButton)
    qapp_85.processEvents()
    assert not ed.big and ed.right_stack.isVisible() and ed.colour_clips.isVisible()
    assert ed.monitor.size() == before and ed.top_split.sizes() == sizes
    for ws in ("edit", "audio", "colour"):                    # (another page always comes with its panels)
        ed.big_picture(True)
        ed.show_workspace(ws)
        assert not ed.big and not ed.big_b.isChecked() and ed.right_stack.isVisible()
    ed.show_workspace("edit")
    assert ed.left_stack.isVisible() and ed.bottom_stack.isVisible()


def test_a_slider_dragged_typed_and_put_back(qapp_85, editor):  # noqa: F811
    ed = editor
    v = _colour(qapp_85, ed)
    row = ed.g_rows["temperature"]
    steps = len(ed.undo_stack)
    _drag(row.slider, 30)
    got = ed.project.clip(v.id).grade["temperature"]
    assert got > 0.1 and row.spin.value() == pytest.approx(got * 100, abs=0.6)
    assert len(ed.undo_stack) == steps + 1                    # (one drag, one step back)
    row.spin.setFocus()
    row.spin.selectAll()
    QTest.keyClicks(row.spin, "-25")
    QTest.keyClick(row.spin, Qt.Key_Return)
    ed._grade_commit()
    assert ed.project.clip(v.id).grade["temperature"] == pytest.approx(-0.25) and row.slider.value() == -25
    QTest.mouseDClick(row.name, Qt.LeftButton)
    ed._grade_commit()
    assert row.spin.value() == 0 and row.slider.value() == 0
    _drag(row.slider, 20)
    ed.undo()
    assert row.slider.value() == 0                            # (undo shows on the slider too)


# ------------------------------------------------------------------ the colour itself
def _ramp():
    g = np.linspace(0, 1, 18)
    return np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3).astype(np.float32)


def test_layers_are_one_table_and_alone_change_nothing_old():
    from udp import vgrade
    a, b, c = {"exposure": 0.3, "look": "golden"}, {"contrast": 0.2, "vibrance": 0.3}, {"temperature": -0.2}
    assert vgrade.chain(a, {}, None) is a and vgrade.chain({}, None) == {}
    px = _ramp()
    one = vgrade.apply_np(px, vgrade.chain(a, b, c), keep=False)
    after = vgrade.apply_np(vgrade.apply_np(vgrade.apply_np(px, a, keep=False), b, keep=False), c, keep=False)
    assert np.abs(one - after).mean() < 0.006                  # (the same as one after the other, without their rounding)
    quick = vgrade.apply_np(px, {**a, "draft": True}, keep=False)
    assert np.abs(quick - vgrade.apply_np(px, a, keep=False)).mean() < 0.01
    assert vgrade.table({"steps": [{}, {}]}) is None


def test_auto_puts_a_dull_clip_right_and_leaves_a_good_one():
    from udp import vgrade
    rng = np.random.default_rng(3)
    good = np.clip(rng.beta(1.1, 1.3, (6000, 1)) + rng.normal(0, 0.16, (6000, 3)), 0, 1)
    dull = np.clip(good ** 1.15 * 0.62 + 0.10, 0, 1)
    g = vgrade.auto_grade(dull)
    assert g and set(g) <= {"exposure", "contrast", "highlights", "shadows", "temperature", "tint", "vibrance"}
    out = vgrade.apply_np(dull.astype(np.float32), g, keep=False)
    assert np.abs(out - good).mean() < 0.5 * np.abs(dull - good).mean()
    blue = np.clip(good * [0.85, 0.95, 1.1], 0, 1)
    assert vgrade.auto_grade(blue).get("temperature", 0) >= 0
    again = vgrade.auto_grade(out)
    assert abs(again.get("exposure", 0)) < 0.5 * abs(g.get("exposure", 1))         # (pressed twice: it does not run away)


def test_one_colour_changes_only_its_own_and_spares_skin():
    from udp import vgrade
    sky, skin, red, grey, leaf = (np.array([c], np.float32) for c in
                                  ([.55, .70, .92], [.80, .58, .46], [.78, .12, .10], [.5, .5, .5], [.25, .5, .2]))
    one = {**vgrade.pick([{}], 0, sky[0]), "stronger": 0.8, "brighter": -0.2}
    f = lambda c, o=one: vgrade.apply_np(c, {"ones": [o]}, keep=False)[0]      # noqa: E731
    for c in (skin, red, grey, leaf):
        assert np.abs(f(c) - c[0]).max() < 0.012
    out = f(sky)
    assert out.max() - out.min() > 1.25 * (sky.max() - sky.min()) and out.argmax() == 2
    shirt = {**vgrade.pick([{}], 0, red[0]), "colour": 1.0}
    assert np.abs(f(skin, shirt) - skin[0]).max() < 0.03 and np.abs(f(red, shirt) - red[0]).max() > 0.15
    assert vgrade.pick([{}], 0, [.5, .5, .5]) is None
    # clicked in the finished picture: found again under what lies over it
    over = [{"exposure": 0.2}, {"temperature": 0.3}, {"look": "warm_film", "lut_mix": 1.0}]
    seen = vgrade.apply_np(sky, vgrade.chain(*over), keep=False)[0]
    want = vgrade.pick([{}], 0, vgrade.apply_np(sky, over[0], keep=False)[0])["at"]
    assert abs(vgrade.pick(over, 0, seen)["at"] - want) < 12


def test_clip_group_and_film_are_painted_saved_and_undone(qapp_85, editor, tmp_path):  # noqa: F811
    from udp import vcache, vedit
    ed = editor
    v = _colour(qapp_85, ed)
    p = ed.project
    other = next(c for c in p.clips if p.track(c.track).kind == "video" and c.media != v.media)
    parts = [i for i in vcache.segments(p) if vcache.seg_span(p, i)[0] >= other.start]
    keys = [vcache.seg_key(p, i) for i in parts]
    QTest.mouseClick(ed.scope_b["film"], Qt.LeftButton)
    ed.g_rows["contrast"].spin.setValue(20)
    ed._grade_commit()
    p = ed.project
    assert p.grades == {"film": {"contrast": 0.2}} and not p.clip(v.id).grade
    assert p.grade_of(p.clip(other.id)) == {"contrast": 0.2} and p.needs_layering()
    assert all(a != vcache.seg_key(p, i) for a, i in zip(keys, parts))           # (rendered parts are made again)
    QTest.mouseClick(ed.scope_b["group"], Qt.LeftButton)
    assert ed.g_rows["contrast"].spin.value() == 0
    strip = ed.colour_clips.strip
    ids = [c.id for c in sorted((c for c in p.clips if p.track(c.track).kind == "video"), key=lambda c: c.start)]
    QTest.mouseClick(strip.row.itemAt(ids.index(other.id)).widget(), Qt.LeftButton)     # (into the group)
    p = ed.project
    assert p.clip(other.id).look_group == p.clip(v.id).look_group == "A"
    ed.g_rows["tint"].spin.setValue(-30)
    ed._grade_commit()
    p = ed.project
    assert p.grade_of(p.clip(other.id)) == {"steps": [{"tint": -0.3}, {"contrast": 0.2}]}
    f = vedit.save(p, str(tmp_path / "x.udpvideo"))
    q = vedit.load(f)
    assert q.grades == p.grades and q.clip(other.id).look_group == "A"
    q.plain_colour([v.id, other.id])
    assert not q.grade_of(q.clip(v.id))
    QTest.mouseClick(ed.colour_reset, Qt.LeftButton)          # (Reset: only the place you are at)
    assert ed.project.grades == {"film": {"contrast": 0.2}}
    ed.undo()
    assert ed.project.grades["A"] == {"tint": -0.3}
    ed.show_workspace("edit")
    assert ed.colour_scope == "clip" and not ed.scope_box.isVisible()


def test_the_film_colour_reaches_the_finished_file(qapp_85, editor, tmp_path):  # noqa: F811
    from udp import vcomp
    ed = editor
    p = ed.project.copy()
    c = next(c for c in p.clips if p.track(c.track).kind == "video")
    comp = vcomp.Compositor()
    plain = comp.render(p, c.start + 0.5, 320, 180).copy()
    p.set_grade([c.id], {"look": "bw"}, "film")
    grey = comp.render(p, c.start + 0.5, 320, 180)
    a, b = plain.pixelColor(160, 90), grey.pixelColor(160, 90)
    assert max(b.red(), b.green(), b.blue()) - min(b.red(), b.green(), b.blue()) <= 2 and (a.red(), a.blue()) != (b.red(), b.blue())


def test_auto_and_pick_by_real_clicks(qapp_85, editor):  # noqa: F811
    from tests.test_phase89 import _until
    ed = editor
    v = _colour(qapp_85, ed)
    QTest.mouseClick(ed.auto_b, Qt.LeftButton)
    assert _until(qapp_85, ed.auto_b.isEnabled, 30)
    canvas = ed.monitor.canvas
    assert _until(qapp_85, lambda: canvas.img is not None and not canvas.img.isNull(), 20)
    img = canvas.img
    fr = canvas.frame_rect()
    best = max(((i, j) for i in range(4, 60) for j in range(4, 30)),            # (the strongest colour of the picture)
               key=lambda q: img.pixelColor(q[0] * img.width() // 64, q[1] * img.height() // 34).hsvSaturation())
    at = QPoint(int(fr.left() + (best[0] / 64) * fr.width()) + 1, int(fr.top() + (best[1] / 34) * fr.height()) + 1)
    one = ed.one_colour
    QTest.mouseClick(one.pick_b, Qt.LeftButton)
    base = dict(ed.project.clip(v.id).props)
    QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, at)
    qapp_85.processEvents()
    assert len(ed.project.clip(v.id).grade["ones"]) == 1 and len(one.dot_b) == 1
    assert canvas.pipette is None and ed.project.clip(v.id).props == base       # (one click; the clip was not moved)
    _drag(one.rows["stronger"].slider, 30)
    assert ed.project.clip(v.id).grade["ones"][0]["stronger"] > 0.1
    QTest.mousePress(one.show_b, Qt.LeftButton)
    assert ed.monitor.override is not None
    QTest.mouseRelease(one.show_b, Qt.LeftButton)
    assert ed.monitor.override is None and "show" not in ed.project.clip(v.id).grade["ones"][0]
    QTest.mouseClick(one.off_b, Qt.LeftButton)
    assert not ed.project.clip(v.id).grade.get("ones") and not one.dot_b
