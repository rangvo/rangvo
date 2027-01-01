"""30 Dec 2026 – captions belong to the video: they follow move, trim, cut, speed, reverse, ramp and delete, come back, and stand clear
of the buttons of Reels, Shorts and TikTok. (The owner's friends: "captions don't follow the video".)"""
import time

import pytest
from PySide6.QtWidgets import QApplication

from udp import vcaptions as vc
from udp import vedit as ve
from udp import vtitles

from .test_night_crop import qapp, qtbot  # noqa: F401

CUES = [(1.0, 2.0, "one two", [(0.0, 0.4, "one"), (0.5, 1.0, "two")]), (3.0, 4.0, "three"), (6.0, 7.6, "four"), (8.0, 9.0, "five")]


def project(dur=10.0, w=1920, h=1080):
    p = ve.Project.new()
    p.width, p.height = w, h
    m = ve.Media("m1", "/x/talk.mp4", "video", dur, w, h, 30.0, True, True, "talk.mp4")
    p.media[m.id] = m
    p.place(m.id, p.tracks_of("video")[-1].id, 0.0)
    p.add_subtitles(CUES)
    return p


def caps(p):
    return {c.gen["text"]: (round(c.start, 2), round(c.end, 2)) for c in vc.captions(p)}


def video(p):
    return sorted((c for c in p.clips if c.media == "m1" and p.track(c.track).kind == "video"), key=lambda c: c.start)


def edit(p, fn):
    q = p.copy()
    fn(q)
    vc.follow(q, p)
    return q


START = {"one two": (1.0, 2.0), "three": (3.0, 4.0), "four": (6.0, 7.6), "five": (8.0, 9.0)}


def test_moved():
    p = project()
    assert caps(p) == START and vc.tied(p) == (4, 4)
    q = edit(p, lambda q: q.move([video(q)[0].id], 5.0))
    assert caps(q) == {k: (a + 5, b + 5) for k, (a, b) in START.items()}


def test_trimmed_and_opened_again():
    p = project()
    q = edit(p, lambda q: q.trim(video(q)[0].id, "in", 3.5))
    assert set(caps(q)) == {"three", "four", "five"} and caps(q)["three"] == (3.5, 4.0) and len(q.waiting) == 1
    q = ve.Project.from_dict(q.to_dict())                                # (saved and opened)
    r = edit(q, lambda r: r.trim(video(r)[0].id, "in", 0.0))
    assert caps(r) == START and not r.waiting
    words = next(c for c in vc.captions(r) if c.gen["text"] == "one two").gen["words"]
    assert [[round(x, 2) for x in w[:2]] for w in words] == [[0.0, 0.4], [0.5, 1.0]]


def test_a_part_cut_out_and_closed_up():
    p = project()
    q = edit(p, lambda q: q.remove_ranges(video(q)[0].id, [(2.5, 5.0)]))
    assert caps(q) == {"one two": (1.0, 2.0), "four": (3.5, 5.1), "five": (5.5, 6.5)}
    q = edit(p, lambda q: q.remove_ranges(video(q)[0].id, [(3.4, 3.6)]))   # (inside a caption: it gets shorter, not cut in two)
    assert caps(q)["three"] == (3.0, 3.8) and caps(q)["four"] == (5.8, 7.4)


def test_a_part_cut_out_and_left_open():
    p = project()

    def fn(q):
        new = q.split(5.0, [video(q)[0].id])
        q.delete([video(q)[0].id])
        assert new
    q = edit(p, fn)
    assert caps(q) == {"four": (6.0, 7.6), "five": (8.0, 9.0)}


def test_faster_backwards_and_a_ramp():
    p = project()
    q = edit(p, lambda q: q.set_speed([video(q)[0].id], 2.0))
    assert caps(q) == {k: (a / 2, b / 2) for k, (a, b) in START.items()}
    words = next(c for c in vc.captions(q) if c.gen["text"] == "one two").gen["words"]
    assert words[1][0] == pytest.approx(0.25, abs=0.02)
    r = edit(q, lambda r: r.set_speed([video(r)[0].id], 1.0))
    assert caps(r) == START
    b = edit(p, lambda q: q.set_speed([video(q)[0].id], reverse=True))
    assert caps(b)["five"] == (1.0, 2.0) and caps(b)["one two"] == (8.0, 9.0)
    m = edit(p, lambda q: q.set_ramp([video(q)[0].id], [[0, 1.0], [0.5, 2.0], [1, 1.0]]))
    v = video(m)[0]
    for c in vc.captions(m):
        assert v.src(c.start) == pytest.approx(c.gen["of"]["a"], abs=0.08)


def test_the_video_deleted_and_the_pieces_in_another_order():
    p = project()
    q = edit(p, lambda q: q.delete([video(q)[0].id]))
    assert caps(q) == {} and not q.waiting

    def swap(q):
        right = q.clip(q.split(5.0, [video(q)[0].id])[0])
        q.move([right.id], 10.0)
        q.move([video(q)[0].id], 5.0)
        q.move([right.id], -15.0)
    q = edit(p, swap)
    assert caps(q) == {"four": (1.0, 2.6), "five": (3.0, 4.0), "one two": (6.0, 7.0), "three": (8.0, 9.0)}


def test_nudged_by_hand_it_stays_and_still_follows():
    p = project()
    three = next(c.id for c in vc.captions(p) if c.gen["text"] == "three")
    q = edit(p, lambda q: q.move([three], 0.5))
    assert caps(q)["three"] == (3.5, 4.5) and caps(q)["four"] == START["four"]
    r = edit(q, lambda r: r.move([video(r)[0].id], 2.0))
    assert caps(r)["three"] == (5.5, 6.5) and caps(r)["four"] == (8.0, 9.6)
    one = next(c.id for c in vc.captions(p) if c.gen["text"] == "one two")
    s = edit(p, lambda s: s.split(1.5, [one]))                           # (a caption cut in two: both follow)
    s = edit(s, lambda s: s.move([video(s)[0].id], 1.0))
    assert sorted((round(c.start, 2), round(c.end, 2)) for c in vc.captions(s))[:2] == [(2.0, 2.5), (2.5, 3.0)]


def test_other_changes_leave_them_alone_and_so_does_off():
    p = project()
    assert vc.follow(p.copy(), p) == 0
    q = edit(p, lambda q: vc.untie(q))
    assert vc.tied(q) == (0, 4)
    r = edit(q, lambda r: r.move([video(r)[0].id], 5.0))
    assert caps(r) == START
    s = edit(q, vc.tie_all)
    assert vc.tied(s) == (4, 4) and caps(s) == START


def test_a_long_video_with_many_captions_is_quick():
    p = ve.Project.new()
    m = ve.Media("m1", "/x/t.mp4", "video", 3600.0, 1920, 1080, 30.0, True, True, "t.mp4")
    p.media[m.id] = m
    p.place(m.id, p.tracks_of("video")[-1].id, 0.0)
    p.add_subtitles([(i * 6.0, i * 6.0 + 5, f"c{i}") for i in range(600)])
    q = p.copy()
    q.remove_ranges(video(q)[0].id, [(i * 12.0 + 5.1, i * 12.0 + 5.9) for i in range(300)])
    t = time.perf_counter()
    vc.follow(q, p)
    assert time.perf_counter() - t < 0.4 and len(vc.captions(q)) == 600
    last = max(vc.captions(q), key=lambda c: c.start)
    assert last.start == pytest.approx(599 * 6.0 - 300 * 0.8, abs=0.2)


# ------------------------------------------------------------------ on the picture
@pytest.mark.parametrize("look", ["bold", "pop", "boxed", "karaoke", "one", "subtitle"])
def test_every_look_stands_clear_on_a_tall_video(qapp, look):
    from udp import vauto
    g = {**vauto._caption_look({"look": look}), "text": "Two lines of\nspoken words"}
    img = vtitles.render("title", g, 270, 480, 0.5, 2.0)
    rows = [y for y in range(0, 480, 2) if any(img.pixelColor(x, y).alpha() > 60 for x in range(0, 270, 3))]
    assert rows and rows[0] >= 0.13 * 480 and rows[-1] <= 0.665 * 480
    wide = vtitles.render("title", {**g, "anchor": "bc"}, 480, 270, 0.5, 2.0)
    low = [y for y in range(0, 270, 2) if any(wide.pixelColor(x, y).alpha() > 60 for x in range(0, 480, 3))]
    assert low[-1] > 0.7 * 270                                           # (a wide video: at the bottom, as before)


# ------------------------------------------------------------------ in the Editor
def test_in_the_editor_one_undo(qapp, qtbot):
    from udp.config import Settings
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(Settings())
    qtbot.addWidget(ed)
    ed.project = project()
    ed.dirty = False
    ed.refresh()
    vid = video(ed.project)[0].id
    assert ed.apply(lambda q: q.move([vid], 5.0), "Moved")
    assert caps(ed.project)["three"] == (8.0, 9.0)
    ed.undo()
    assert caps(ed.project) == START and vc.tied(ed.project) == (4, 4)
    ed.redo()
    assert caps(ed.project)["three"] == (8.0, 9.0)
    t = ed.text_panel
    t.refresh()
    assert t.follow_c.isChecked() and t.safe_c.isChecked()
    t.follow_c.click()
    assert vc.tied(ed.project) == (0, 4) and not t.follow_c.isChecked()
    t.follow_c.click()
    assert vc.tied(ed.project) == (4, 4)
    t.all_b.click()
    assert ed.timeline.selected == {c.id for c in vc.captions(ed.project)}
    ed._gen_edit("size", 0.1, now=True)                                  # one value for all, the rest as it was
    assert {c.gen["size"] for c in vc.captions(ed.project)} == {0.1} and len(caps(ed.project)) == 4
    ed.dirty = False
    QApplication.processEvents()
