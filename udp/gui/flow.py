"""Phase 67: a layout that puts its widgets side by side and goes on to a new line when the window is narrow (like
words in a paragraph) – so a long row of buttons never makes the window wider than the screen."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing: int = 8, vspacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._h, self._v = spacing, vspacing
        self._right_from: int | None = None      # items from this index on are kept together at the right end

    # -------------------------------------------------- QLayout
    def addItem(self, item):
        self._items.append(item)

    def addWidget(self, w):                    # noqa: N802 (Qt's name)
        super().addWidget(w)

    def add_right(self, w):
        """The widgets added from now on stay together at the right end of the last line."""
        if self._right_from is None:
            self._right_from = len(self._items)
        self.addWidget(w)

    def count(self):
        return len(self._items)

    def itemAt(self, i):                       # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):                       # noqa: N802
        if 0 <= i < len(self._items):
            if self._right_from is not None and i < self._right_from:
                self._right_from -= 1
            return self._items.pop(i)
        return None

    def expandingDirections(self):             # noqa: N802
        return Qt.Orientations(0)

    def hasHeightForWidth(self):               # noqa: N802
        return True

    def heightForWidth(self, width):           # noqa: N802
        return self._lay(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):               # noqa: N802
        super().setGeometry(rect)
        self._lay(rect, False)

    def sizeHint(self):                        # noqa: N802
        w = h = 0
        for it in self._visible():
            s = it.sizeHint()
            w += s.width() + self._h
            h = max(h, s.height())
        m = self.contentsMargins()
        return QSize(w + m.left() + m.right(), h + m.top() + m.bottom())

    def minimumSize(self):                     # noqa: N802
        """As narrow as the widest single widget (the right-end group counts as one)."""
        w = h = 0
        for group in self._groups():
            gw = sum(it.minimumSize().width() for it in group) + self._h * (len(group) - 1)
            w = max(w, gw)
            h = max([h] + [it.minimumSize().height() for it in group])
        m = self.contentsMargins()
        return QSize(w + m.left() + m.right(), h + m.top() + m.bottom())

    # -------------------------------------------------- placing
    def _visible(self):
        return [it for it in self._items if not (it.widget() and it.widget().isHidden())]

    def _groups(self):
        """Each widget on its own; the right-end ones as one block."""
        vis = self._visible()
        if self._right_from is None:
            return [[it] for it in vis]
        right = set(id(it) for it in self._items[self._right_from:])
        left = [[it] for it in vis if id(it) not in right]
        tail = [it for it in vis if id(it) in right]
        return left + ([tail] if tail else [])

    def _lay(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        lines, line, x = [], [], 0
        for group in self._groups():
            gw = sum(it.sizeHint().width() for it in group) + self._h * (len(group) - 1)
            gw = min(gw, r.width())
            if line and x + gw > r.width():
                lines.append(line)
                line, x = [], 0
            line.append((group, gw))
            x += gw + self._h
        if line:
            lines.append(line)
        y = r.y()
        last = len(lines) - 1
        for n, ln in enumerate(lines):
            lh = max(max(it.sizeHint().height() for it in g) for g, _w in ln)
            if not test:
                x = r.x()
                for k, (group, gw) in enumerate(ln):
                    if (self._right_from is not None and n == last and k == len(ln) - 1
                            and any(it is self._items[self._right_from] for it in group)):
                        x = max(x, r.right() + 1 - gw)          # (the right-end block: at the right edge)
                    for it in group:
                        s = it.sizeHint()
                        w = min(s.width(), r.width())
                        it.setGeometry(QRect(QPoint(x, y + (lh - s.height()) // 2), QSize(w, s.height())))
                        x += w + self._h
            y += lh + self._v
        return y - self._v - rect.y() + m.bottom() if lines else m.top() + m.bottom()


def flow_of(widgets, parent=None, right=()) -> FlowLayout:
    lay = FlowLayout(parent)
    lay.setContentsMargins(0, 0, 0, 0)
    for w in widgets:
        lay.addWidget(w)
    for w in right:
        lay.add_right(w)
    return lay


__all__ = ["FlowLayout", "flow_of"]
