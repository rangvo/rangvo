"""Phase 142, step 1 – what stayed of it: skins that can be told apart in Settings, and nothing moves over the page while PDF
Tools works. (The softer colours were tried on 27 Dec 2026 and taken back by the owner the same evening: 141's look stays.)"""
from __future__ import annotations

import os
import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)
from .test_phase99 import win as plain_win  # noqa: F401  (the main window, 1366 × 768)
from .test_phase141 import ROOT, contrast, lum, pump

@pytest.fixture()
def win(qapp_85, plain_win):  # noqa: F811
    from udp.gui import theme
    yield plain_win
    if theme.SKIN != "Clean":
        theme.apply(qapp_85, "Clean")


def test_each_skin_can_be_recognised_in_settings(qapp_85):  # noqa: F811
    from udp.gui import theme
    was = theme.SKIN
    try:
        pics = {}
        for name in theme.SKINS:
            im = theme.skin_swatch(name).pixmap(18, 18).toImage()
            k = im.width() / 18
            edge, ground, dot = (im.pixelColor(int(x * k), int(y * k)).name() for x, y in ((9, 1), (3.5, 9), (10.3, 9)))
            pics[name] = (ground, dot)
            assert ground == theme.SKINS[name]["NAV_BG"] and dot == theme.SKINS[name]["ACCENT"]
            for on in theme.SKINS:                                       # its edge shows in every skin's list
                assert max(contrast(edge, theme.SKINS[on][g]) for g in ("PANEL", "PANEL_2")) >= 2.5, (name, on)
        assert len(set(pics.values())) == 3 and lum(pics["Clean"][0]) > 0.5 > 0.1 > lum(pics["Dark"][0])
    finally:
        theme.set_skin(was)


def test_nothing_moves_over_the_page_while_pdf_tools_works(qapp_85, win, monkeypatch):  # noqa: F811
    from udp.gui import motion, theme
    gui = os.path.join(ROOT, "udp", "gui")
    for n in os.listdir(gui):
        if n.endswith(".py"):
            with open(os.path.join(gui, n), encoding="utf-8") as f:
                assert "WorkMark" not in f.read(), n
    monkeypatch.setattr(motion, "FORCE", True)
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    r = ed.result
    r.busy("Reading the text…")
    pump(qapp_85, 0.5)
    a = win.grab().toImage()
    pump(qapp_85, 0.4)
    assert win.grab().toImage() == a                                     # how far isn't known: still, no loop
    assert r.prog.isVisible() and r.prog.height() == 4 and not r.prog.known
    assert (r.prog.x(), r.prog.width()) == (0, r.width())                # as wide as its row
    assert not ed.view.area.findChildren(type(r.prog))
    r.progress(0.33)
    pump(qapp_85, 0.6)
    assert r.msg.text() == "Reading the text… 33 %" and abs(r.prog.shown - 0.33) < 0.01
    x = r.prog.mapTo(win, r.prog.rect().topLeft())
    im = win.grab().toImage()
    k = im.devicePixelRatio()
    got = [im.pixelColor(int((x.x() + r.prog.width() * p) * k), int((x.y() + 2) * k)).name() for p in (0.1, 0.3, 0.36, 0.9)]
    assert got == [theme.ACCENT, theme.ACCENT, theme.BORDER, theme.BORDER]
    r.progress(0.4, "page 3 of 17")
    assert r.msg.text() == "Reading the text – page 3 of 17"
    r._began = time.monotonic() - 12.2
    r._say()
    assert r.msg.text().endswith("page 3 of 17 · 12 s")
    r.done("Done")
    assert not r.prog.isVisible() and not r._clock.isActive() and r.msg.text() == "Done"
    r.busy("Again")
    assert r.prog.shown == 0
    r.fail("No")
    assert not r.prog.isVisible() and not r._clock.isActive()


def test_the_editors_media_list_and_right_panel(qapp_85, win, tmp_path):  # noqa: F811
    """Three faults seen in his picture of 27 Dec: "×2" on an empty timeline, the right panel cut off, a long name cut."""
    from PySide6.QtWidgets import QScrollArea

    from udp import vedit as ve
    win.show_page("video")
    win.page("video").show_editor()
    ed = win.page("video")._editor
    m = ve.Media(id="m1", path=str(tmp_path / "gemini_generated_image_f8607bf3673d8a02_final_version.mp4"), kind="video",
                 duration=6.0, width=1280, height=720, has_audio=False, has_video=True)
    ed.project.media[m.id] = m
    ed._fill_bin()
    name = ed.bin.item(0).text().split("\n")[0]
    room = ed.bin.viewport().width() - ed.bin.iconSize().width() - 26
    assert "…" in name and ed.bin.fontMetrics().horizontalAdvance(name.replace("\u200b", "")) <= room * 1.8 + 1
    ed.place_media([m.id], None, 0.0)
    pump(qapp_85, 0.1)
    assert "timeline ×1" in ed.bin.item(0).text()
    for chosen in (set(), {ed.project.clips[0].id}):
        ed.timeline.set_selection(chosen)
        pump(qapp_85, 0.2)
        for a in ed.right_stack.findChildren(QScrollArea):
            if a.isVisible() and a.widget() is not None:
                assert a.widget().width() <= a.viewport().width() + 1, (a.widget().width(), a.viewport().width())
    ed.undo()
    pump(qapp_85, 0.1)
    assert not ed.project.clips and "timeline" not in ed.bin.item(0).text()
