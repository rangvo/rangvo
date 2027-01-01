"""30 Dec 2026 – the Colour page can be gone through frame by frame (a slider under the picture, the wheel, ← →), and the
picture fills the screen with one key (Ctrl+` as in Premiere, Ctrl+F as in DaVinci). Real keys, clicks and drags."""
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tests.test_colour_page import _colour  # noqa: E402
from tests.test_phase85 import media, qapp_85  # noqa: E402,F401
from tests.test_phase89 import _pick, editor  # noqa: E402,F401


def _pump(app, n=8):
    for _ in range(n):
        app.processEvents()


def _frame(ed):
    return round(ed.playhead / ed.project.frame())


def test_the_slider_goes_through_the_picked_clip_frame_by_frame(qapp_85, editor):  # noqa: F811
    ed = editor
    assert not ed.walk.isVisible()                                   # (the Edit page has its timeline)
    v = _colour(qapp_85, ed)
    w, s = ed.walk, ed.walk.slider
    fr = ed.project.frame()
    assert w.isVisible() and s.width() > 200
    assert ed.monitor.parentWidget().mapToGlobal(QPoint(0, ed.monitor.height())).y() <= w.mapToGlobal(QPoint(0, 0)).y() + 1
    n = round((v.end - v.start) / fr)
    assert (s.minimum(), s.maximum()) == (0, n - 1) and w.where.text().endswith(f"of {n}")
    y = s.height() // 2
    asked = []
    seek = ed.monitor.seek
    ed.monitor.seek = lambda t: (asked.append(round(t / fr)), seek(t))[1]
    QTest.mousePress(s, Qt.LeftButton, Qt.NoModifier, QPoint(s.x_of(2), y))
    for k in (n // 4, n // 2, 3 * n // 4):
        QTest.mouseMove(s, QPoint(s.x_of(k), y))
        assert abs(_frame(ed) - round(v.start / fr) - k) <= max(1, n // 100)     # the picture follows while it is dragged
        assert w.where.text() == f"Frame {s.value() + 1} of {n}" and ed.monitor.dragging
    QTest.mouseRelease(s, Qt.LeftButton, Qt.NoModifier, QPoint(s.x_of(3 * n // 4), y))
    ed.monitor.seek = seek
    assert not ed.monitor.dragging and len(set(asked)) >= 4
    at = _frame(ed)
    _pump(qapp_85)
    assert QApplication.focusWidget() in (ed.monitor, None) or ed.monitor.isAncestorOf(QApplication.focusWidget())
    QTest.keyClick(ed.monitor, Qt.Key_Right)                         # one frame on, two back
    assert _frame(ed) == at + 1 and s.value() == at + 1 - round(v.start / fr)
    QTest.keyClick(ed.monitor, Qt.Key_Left)
    QTest.keyClick(ed.monitor, Qt.Key_Left)
    assert _frame(ed) == at - 1
    for d, want in ((-120, at), (120, at - 1)):                      # the wheel: one frame a notch
        p = QPointF(20, y)
        QApplication.sendEvent(s, QWheelEvent(p, s.mapToGlobal(p), QPoint(), QPoint(0, d), Qt.NoButton, Qt.NoModifier,
                                              Qt.NoScrollPhase, False))
        assert _frame(ed) == want and s.value() == want - round(v.start / fr)


def test_the_whole_film_and_the_big_picture(qapp_85, editor):  # noqa: F811
    ed = editor
    _colour(qapp_85, ed)
    ed.set_colour_scope("film")
    total = round(ed.project.duration() / ed.project.frame())
    assert ed.walk.slider.maximum() == total - 1
    ed.set_colour_scope("clip")
    ed.show_workspace("edit")
    assert not ed.walk.isVisible()
    ed.big_picture(True)                                             # (no timeline now: the slider is there)
    _pump(qapp_85)
    assert ed.walk.isVisible() and ed.walk.slider.maximum() == total - 1
    ed.big_picture(False)
    assert not ed.walk.isVisible()


@pytest.mark.parametrize("key", [Qt.Key_QuoteLeft, Qt.Key_F])
@pytest.mark.parametrize("ws", ["edit", "colour"])
def test_one_key_fills_the_screen_and_gives_everything_back(qapp_85, editor, key, ws):  # noqa: F811
    ed = editor
    _colour(qapp_85, ed)
    ed.show_workspace(ws)
    _pump(qapp_85)
    ed.window().activateWindow()
    ed.monitor.setFocus()
    before, sizes = ed.monitor.size(), ed.mon_row.sizes()
    QTest.keyClick(ed.monitor, key, Qt.ControlModifier)
    _pump(qapp_85)
    win = ed._full
    assert win is not None and win.isFullScreen() and ed.monitor.window() is win
    assert ed.monitor.size() == win.size() and win.size() == ed.window().screen().size()
    assert win.bar.isVisible() and win.walk.slider.maximum() == round(ed.project.duration() / ed.project.frame()) - 1
    ed.set_playhead(0.4)
    at = _frame(ed)
    QTest.keyClick(ed.monitor, Qt.Key_Right)
    assert _frame(ed) == at + 1 and win.walk.slider.value() == at + 1
    win._quiet.stop()
    win._rest()
    assert not win.bar.isVisible()                                   # (nothing over the picture while you look)
    c = ed.monitor.canvas                                            # (the pointer over the picture, no button held)
    for x in (200, 260):
        p = QPointF(x, 200)
        QApplication.sendEvent(c, QMouseEvent(QEvent.MouseMove, p, c.mapToGlobal(p), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    _pump(qapp_85)
    assert win.bar.isVisible()
    steps = len(ed.undo_stack)
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, QPoint(300, 300))  # (a drag on the picture moves no clip here)
    QTest.mouseMove(c, QPoint(400, 340))
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, QPoint(400, 340))
    assert len(ed.undo_stack) == steps and ed.monitor.bare
    QTest.keyClick(ed.monitor, Qt.Key_Escape if key == Qt.Key_F else key,
                   Qt.NoModifier if key == Qt.Key_F else Qt.ControlModifier)
    _pump(qapp_85)
    assert ed._full is None and ed.monitor.window() is ed.window() and ed.monitor.isVisible()
    assert ed.monitor.size() == before and ed.mon_row.sizes() == sizes and ed.workspace == ws and not ed.monitor.bare
    QTest.mouseClick(ed.full_b, Qt.LeftButton) if ed.full_b.isVisible() else ed.full_screen()
    _pump(qapp_85)
    assert ed._full is not None
    QTest.mouseDClick(ed.monitor.canvas, Qt.LeftButton, Qt.NoModifier, QPoint(300, 300))
    _pump(qapp_85)
    assert ed._full is None and ed.monitor.size() == before


def test_a_narrow_window_stays_as_narrow(qapp_85, editor):  # noqa: F811
    ed = editor
    _colour(qapp_85, ed, 1100, 614)
    assert ed.window().width() <= 1100 or ed.window().minimumSizeHint().width() <= 1254
