"""31 Dec 2026, piece 14 – the small pages on the left lie in the middle: as much room left as right, at every width of the panel, with and
without a scroll bar, with 1 page and with 300. Measured on what is painted."""
import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage

from .test_phase34 import _open, app, make, pump, wait  # noqa: F401


def _px(w):
    q = w.grab().toImage().convertToFormat(QImage.Format_RGB888)
    return np.frombuffer(q.constBits(), np.uint8).reshape(q.height(), q.bytesPerLine())[:, :q.width() * 3].reshape(q.height(), q.width(), 3).astype(int), q.width()


@pytest.mark.parametrize("pages", [1, 300])
def test_as_much_room_left_as_right(app, settings, tmp_path, pages):  # noqa: F811
    from udp.gui import theme
    _page, ed = _open(app, settings, make(tmp_path / "a.pdf", pages))
    panel, lst = ed.pages, ed.pages.list
    assert wait(app, lambda: lst.count() == pages, 20)
    assert wait(app, lambda: not lst.item(0).icon().isNull(), 10)
    colour = QColor(theme.ACCENT)
    want = np.array([colour.red(), colour.green(), colour.blue()])
    for width in (165, 172, 181, 200, 217, 233, 260):
        panel.setFixedWidth(width)
        pump(app, 0.25)
        a, full = _px(lst)
        on = np.abs(a - want).max(axis=2) < 12
        cols = np.flatnonzero(on.sum(axis=0) > 60)           # the two upright sides of the chosen page's frame
        assert len(cols), width
        left, right = int(cols.min()), full - 1 - int(cols.max())
        assert abs(left - right) <= 1, (pages, width, left, right)
        assert min(left, right) >= 4, (pages, width, left, right)
        bar = lst.verticalScrollBar().isVisible()
        assert bar == (pages == 300)
        ic = lst.item(0).icon()                              # … and the page in its frame
        assert not ic.isNull()
        r = lst.frame_rect(0)
        assert abs((r.left() + lst.viewport().x()) - left) <= 1 and r.width() > lst.iconSize().width()
