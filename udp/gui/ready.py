"""The "not available yet" rule (Phase 88) – one rule for the whole app.

A button that can't work yet (a PDF tool with no PDF open, Undo with nothing to undo …) looked exactly like one that
can, so a click seemed to do nothing (the owner: "user get confused and clicking and thinking its not working").
Now such a control is registered once:

    ready.needs(button, lambda: page.doc is not None, "Open a PDF first")

and from then on, while it can't work:
- it is faded (lower opacity, icon and text alike),
- hovering it says only what is needed ("Open a PDF first"),
- a click doesn't vanish into nothing: the reason pops up right at the button.
The moment it can work it is back to normal by itself – checked a few times a second while it is on screen, the
moment it comes on screen, and again at the instant of a click (so a click right after adding a file is never lost).

The rule never switches a control on or off: its own code keeps that (e.g. "Convert all" while a conversion runs,
Save while nothing changed), so the two never fight. Code that calls click() itself goes straight through, as
before (the action's own checks still apply)."""
from __future__ import annotations

import weakref

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QGraphicsOpacityEffect, QToolTip, QWidget

_ITEMS: list = []                      # [weakref(widget), check, why]
_TIMER: QTimer | None = None
_FILTER = None
_OWN = "_ready_tip"                    # the widget's own tooltip, kept while the "why" shows
_BY_US = "_ready_off"                  # True while the rule shows it as "not yet"
_SHOWN = "_ready_shown"                # the tooltip this rule put on it (to notice when its own code changes the tip)
FADED = 0.45                           # how far a "not yet" control is faded


def needs(widget: QWidget, check, why: str) -> QWidget:
    """Fade `widget` while check() is False; hovering or clicking it says `why` (words, or a function
    that gives them). Returns the widget."""
    for item in _ITEMS:
        if item[0]() is widget:                 # (registered again: the newer condition)
            item[1], item[2] = check, why
            break
    else:
        _ITEMS.append([weakref.ref(widget), check, why])
        widget.installEventFilter(_filter())
    _apply(widget, check, why)
    _start()
    return widget


def waiting(widget: QWidget) -> bool:
    """Is it shown as "not available yet" right now?"""
    return bool(getattr(widget, _BY_US, False))


def own_tip(widget: QWidget) -> str:
    """Its own tooltip – also while the rule shows the reason instead."""
    return getattr(widget, _OWN, "") if waiting(widget) else widget.toolTip()


def set_tip(widget: QWidget, tip: str) -> None:
    """Give it a new tooltip of its own (shown now, or once it is ready)."""
    if waiting(widget):
        setattr(widget, _OWN, tip)
    else:
        widget.setToolTip(tip)


def refresh() -> None:
    """Check them all now (after a change that should show at once – a file opened, a project closed)."""
    alive = []
    for item in _ITEMS:
        w = item[0]()
        if w is None:
            continue
        try:
            if w.isVisible():                    # (hidden ones are checked when they come on screen – cheap)
                _apply(w, item[1], item[2])
        except RuntimeError:                     # (deleted on the Qt side)
            continue
        alive.append(item)
    _ITEMS[:] = alive


def _ok(check) -> bool:
    try:
        return bool(check())
    except Exception:  # noqa: BLE001 – a check that fails means "not now"
        return False


def _apply(w: QWidget, check, why: str) -> bool:
    ok = _ok(check)
    by_us = bool(getattr(w, _BY_US, False))
    if by_us and w.toolTip() != getattr(w, _SHOWN, None):
        setattr(w, _OWN, w.toolTip())            # (its own code gave it a new tip meanwhile: that is its tip now)
    elif not by_us:
        setattr(w, _OWN, w.toolTip())
    if not ok:
        tip = why() if callable(why) else why    # (only what it needs – short; its own tip comes back when ready)
        if not by_us:
            setattr(w, _BY_US, True)
            _fade(w, True)
        if w.toolTip() != tip:
            w.setToolTip(tip)
        setattr(w, _SHOWN, tip)
    elif by_us:
        setattr(w, _BY_US, False)
        _fade(w, False)
        w.setToolTip(getattr(w, _OWN, ""))
    return ok


def _fade(w: QWidget, on: bool) -> None:
    if on:
        if not isinstance(w.graphicsEffect(), QGraphicsOpacityEffect):
            eff = QGraphicsOpacityEffect(w)
            eff.setOpacity(FADED)
            w.setGraphicsEffect(eff)
    elif isinstance(w.graphicsEffect(), QGraphicsOpacityEffect):
        w.setGraphicsEffect(None)


class _Filter(QObject):
    """A click (or Space / Enter) on a "not yet" control: checked once more at that instant; still not ready –
    the reason shows at the button and the click goes no further."""

    def eventFilter(self, obj, ev):  # noqa: N802
        t = ev.type()
        if t == QEvent.Show:                      # (coming on screen: checked at once, so it never looks stale)
            item = next((i for i in _ITEMS if i[0]() is obj), None)
            if item is not None:
                _apply(obj, item[1], item[2])
            return False
        if t not in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
                     QEvent.KeyPress, QEvent.KeyRelease):
            return False
        if not getattr(obj, _BY_US, False):
            return False
        if t in (QEvent.KeyPress, QEvent.KeyRelease) and \
                ev.key() not in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Select):
            return False
        item = next((i for i in _ITEMS if i[0]() is obj), None)
        if item is None or _apply(obj, item[1], item[2]):
            return False                          # (ready after all: the click goes through)
        if t in (QEvent.MouseButtonRelease, QEvent.KeyRelease):
            QToolTip.showText(obj.mapToGlobal(obj.rect().bottomLeft()), obj.toolTip(), obj)
        return True


def _filter() -> _Filter:
    global _FILTER
    if _FILTER is None:
        _FILTER = _Filter()
    return _FILTER


def menu_needs(menu, action, check, why: str) -> None:
    """The same rule for a menu item: each time the menu opens, the item is greyed while check() is False and
    hovering it says `why` (a menu has no "click and nothing happens" any more either)."""
    menu.setToolTipsVisible(True)
    own = action.toolTip() if action.toolTip() != action.text() else ""

    def update():
        ok = _ok(check)
        action.setEnabled(ok)
        action.setToolTip(own if ok else why)
    menu.aboutToShow.connect(update)
    update()


def _start() -> None:
    global _TIMER
    if _TIMER is None:
        _TIMER = QTimer()
        _TIMER.setInterval(300)
        _TIMER.timeout.connect(refresh)
        _TIMER.start()
