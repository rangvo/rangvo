"""Phase 138: the parts of the side menu that move or explain it – the shortcut beside each name (`NavKeys`), the mark
that glides to the page on screen (`NavMark`) and the strip at the window's left edge that slides a hidden menu in
over the page (`Edge`). The menu itself, hiding it and folding it are in `main_window.py`."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QToolTip, QWidget
from shiboken6 import isValid

from . import motion, theme

RIGHT = 6                              # … ends this far from the item's right side
KEY_SIZE = 0.78                        # … and is this much of the name's size (27 Dec: Windows draws Inter wider)
KEY_ROLE = Qt.UserRole + 20            # a menu item's shortcut, as text ("Ctrl+1")


def key_font(font):
    f = QFont(font)
    f.setPointSizeF(max(7.0, f.pointSizeF() * KEY_SIZE))
    return f


def key_fits(fm, name: str, key: str, width: int) -> bool:
    """Is there room for the shortcut after the name? (44: the margins and the icon before it)"""
    return 44 + fm.horizontalAdvance(name) + 4 + round(fm.horizontalAdvance(key) * KEY_SIZE) + RIGHT <= width


class NavKeys(QStyledItemDelegate):
    """The menu's items as the skin draws them, with the shortcut small at the right (not while folded, and not
    where the name needs the room)."""

    def tip(self, index) -> str:
        name, key = index.data(Qt.ToolTipRole) or "", index.data(KEY_ROLE) or ""
        return f"{name} ({key})" if name and key else name

    def helpEvent(self, e, view, opt, index) -> bool:
        if e.type() == QEvent.ToolTip and self.tip(index):
            QToolTip.showText(e.globalPos(), self.tip(index), view)
            return True
        return super().helpEvent(e, view, opt, index)

    def paint(self, p, opt, index) -> None:
        super().paint(p, opt, index)
        key, name = index.data(KEY_ROLE) or "", index.data(Qt.DisplayRole) or ""
        if not key or not name:
            return
        if not key_fits(opt.fontMetrics, name, key, opt.rect.width()):
            return
        r = opt.rect.adjusted(0, 0, -RIGHT, 0)
        chosen = bool(opt.state & QStyle.State_Selected)
        c = QColor(theme.NAV_SEL_TEXT if chosen else theme.NAV_MUTED)
        c.setAlpha(190 if chosen else 200)
        p.save()
        p.setFont(key_font(opt.font))
        p.setPen(c)
        p.drawText(r, Qt.AlignRight | Qt.AlignVCenter, key)
        p.restore()


class NavMark(QWidget):
    """The small bar beside the page on screen. It glides there – so the eye follows – and jumps when the menu itself
    moved (folded, scrolled, another size)."""
    WIDTH, HEIGHT = 3, 18

    def __init__(self, nav):
        super().__init__(nav.viewport())
        self.nav = nav
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._anim = None
        nav.viewport().installEventFilter(self)
        nav.verticalScrollBar().valueChanged.connect(lambda _v: self.follow(False))

    def goal(self) -> QRect:
        it = self.nav.currentItem()
        if it is None or it.isHidden():
            return QRect(0, -50, self.WIDTH, self.HEIGHT)
        r = self.nav.visualItemRect(it)
        return QRect(r.left() + 3, r.top() + (r.height() - self.HEIGHT) // 2, self.WIDTH, self.HEIGHT)

    def follow(self, glide: bool = True) -> None:
        if self._anim is not None and isValid(self._anim):
            self._anim.stop()
        self._anim = None
        to = self.goal()
        if self.geometry() == to:
            return
        self.show()
        self.raise_()
        if glide and motion.allowed() and self.isVisible() and self.y() >= 0 and to.y() >= 0:
            self._anim = motion.run(self, motion.MARK_MS, self.geometry(), to, self.setGeometry)
        else:
            self.setGeometry(to)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Resize:
            QTimer.singleShot(0, lambda: isValid(self) and self.follow(False))
        return False

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.NAV_SEL_TEXT if theme.NAV_SELECT == theme.ACCENT else theme.ACCENT))
        p.drawRoundedRect(QRectF(self.rect()), 1.5, 1.5)
        p.end()


class Edge(QWidget):
    """While the menu is hidden: a thin strip at the window's left edge. Rest the pointer there (or click) and the
    menu slides in over the page, which doesn't move; it goes when the pointer leaves it or a page is chosen."""
    WIDTH = 8
    REST_MS, LEAVE_MS, NEAR = 140, 350, 24

    def __init__(self, win, body):
        super().__init__(body)
        self.win, self.body = win, body
        self.setFixedWidth(self.WIDTH)
        self.setCursor(Qt.PointingHandCursor)
        self.is_open = False
        self._pushed = False                 # (slid in beside the page, not over it: a video window is on it)
        self._anim = None
        self._away_ms = 0
        self._rest = QTimer(self, singleShot=True, interval=self.REST_MS)
        self._rest.timeout.connect(self.open)
        self._watch = QTimer(self, interval=70)
        self._watch.timeout.connect(self._look)
        body.installEventFilter(self)
        self.hide()

    # ---- the strip
    def set_tip(self, key: str) -> None:
        self.setToolTip(f"Menu ({key})" if key else "Menu")

    def eventFilter(self, obj, e):
        if obj is self.body and e.type() == QEvent.Resize:
            self.setGeometry(0, 0, self.WIDTH, self.body.height())
            if self.is_open and not self._pushed:
                self.win.side_nav.resize(self.win.side_nav.width(), self.body.height())
        return False

    def enterEvent(self, e) -> None:
        self._rest.start()
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._rest.stop()
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, _e) -> None:
        self._rest.stop()
        self.open()

    def paintEvent(self, _e) -> None:
        h = 46
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        c = QColor(theme.ACCENT if self.underMouse() else theme.INDICATOR)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(2, (self.height() - h) / 2, 3, h), 1.5, 1.5)
        p.end()

    # ---- the menu over the page
    def pointer(self) -> QPoint:
        return self.body.mapFromGlobal(QCursor.pos())

    def _stop(self) -> None:
        if self._anim is not None and isValid(self._anim):
            self._anim.stop()
        self._anim = None

    def open(self) -> None:
        if self.is_open or not self.isVisible():
            return
        side, w = self.win.side_nav, self.win.side_nav.width()
        self._stop()
        self.is_open, self._away_ms = True, 0
        self._pushed = motion.has_native(self.win.stack)
        if self._pushed:
            self.win.menu_in_layout(True)
            side.show()
        else:
            self.win.menu_in_layout(False)
            side.setGeometry(-w if motion.allowed() else 0, 0, w, self.body.height())
            side.show()
            side.raise_()
            if motion.allowed():
                self._anim = motion.run(self, motion.MENU_MS, -w, 0, lambda x: side.move(int(x), 0))
        self._watch.start()

    def shut(self, at_once: bool = False) -> None:
        """Out again. (The menu isn't moved by hand while it stands in the layout.)"""
        self._watch.stop()
        self._rest.stop()
        if not self.is_open:
            return
        self.is_open = False
        self._stop()
        side = self.win.side_nav
        if self._pushed or at_once or not motion.allowed():
            side.hide()
            return
        self._anim = motion.run(self, motion.MENU_MS, side.x(), -side.width(), lambda x: side.move(int(x), 0), self._gone)

    def _gone(self) -> None:
        if not self.is_open and self.win.s.menu_hidden:
            self.win.side_nav.hide()

    def _look(self) -> None:
        if QApplication.activeModalWidget() is not None:       # (Settings, opened from the menu)
            self.shut()
            return
        if QApplication.activePopupWidget() is not None:
            return
        at, side = self.pointer(), self.win.side_nav
        on_it = -self.NEAR <= at.x() <= side.width() + self.NEAR and 0 <= at.y() <= self.body.height()
        self._away_ms = 0 if on_it else self._away_ms + self._watch.interval()
        if self._away_ms >= self.LEAVE_MS:
            self.shut()
