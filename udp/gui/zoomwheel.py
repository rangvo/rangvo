"""Ctrl + mouse wheel zoom for page views (Phase 32) – PDF Tools' page view and the Reader.

Each wheel notch zooms by 10 % around the mouse pointer (the spot under it stays put); a touchpad pinch on Windows
arrives as Ctrl + wheel, so it works too. Notches are gathered for 40 ms and drawn once, so fast scrolling stays
smooth. Without Ctrl the wheel scrolls as before."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer

STEP = 1.1
MIN_ZOOM, MAX_ZOOM = 0.1, 8.0


class CtrlWheelZoom(QObject):
    """Watches a scroll area's viewport. apply(new_zoom, anchor) is called with the zoom to use and the viewport
    point to keep still; get() returns the zoom now."""

    def __init__(self, area, get, apply):
        super().__init__(area)
        self.area, self.get, self.apply = area, get, apply
        self._steps = 0.0
        self._pos = QPointF()
        self._timer = QTimer(self, singleShot=True, interval=40)
        self._timer.timeout.connect(self._flush)
        area.viewport().installEventFilter(self)
        # Phase 34: also the page widget itself – the wheel lands on it, not on the viewport behind it, and Qt hands
        # a wheel event on to the parent only in some cases (so on some PCs Ctrl + wheel did nothing)
        if area.widget() is not None:
            area.widget().installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Wheel and e.modifiers() & Qt.ControlModifier:
            d = e.angleDelta().y() or e.angleDelta().x()
            if d:
                self._steps += d / 120.0
                vp = self.area.viewport()
                self._pos = e.position() if obj is vp else QPointF(obj.mapTo(vp, e.position().toPoint()))
                self._timer.start()
            e.accept()
            return True                                  # (Ctrl + wheel never scrolls)
        return False

    def _flush(self):
        steps, self._steps = self._steps, 0.0
        old = self.get()
        new = max(MIN_ZOOM, min(MAX_ZOOM, old * (STEP ** steps)))
        if abs(new - old) > 1e-4:
            self.apply(new, self._pos)


def keep_point(area, content_pt: QPointF, ratio: float, anchor: QPointF) -> None:
    """After zooming by `ratio`, scroll so the content point that was under `anchor` is under it again."""
    area.horizontalScrollBar().setValue(int(content_pt.x() * ratio - anchor.x()))
    area.verticalScrollBar().setValue(int(content_pt.y() * ratio - anchor.y()))
