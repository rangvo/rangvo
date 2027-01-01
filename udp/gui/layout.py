"""Window layout (Phase 25): pages in their own window or as dockable panels, picture-in-picture for the Player,
and the layout remembered between starts.

Every page lives in a "holder" widget (header + page). Normally the holder sits in the main window's page stack.
`LayoutManager` can move it
* into its **own window** (`PageWindow` – a normal window with its own taskbar button, can go to another screen and
  can be kept on top), or
* into a **panel** (`QDockWidget`) in the main window – it can be snapped to a side, stacked as tabs with other
  panels or torn off as a floating panel;
and back. The stack then shows a small placeholder with "Show it" / "Bring it back here".

Moving a page only re-parents its widgets: nothing is rebuilt, so a playing video, an open PDF or a running
download list keep going. (The Player's video is a native child window; Qt re-parents it and keeps the same
window handle, which libmpv draws into.)

Saved in `settings.window_layout` (when `settings.remember_layout` is on): the main window's geometry and dock
state, the last page, and for each detached page its mode, window geometry and "keep on top".
"""
from __future__ import annotations

import base64

from PySide6.QtCore import QByteArray, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QDockWidget, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from .. import APP_NAME
from . import theme

PIP_SIZE = (480, 270)            # only the video (mpv shows its own small controls on hover)


def _b64(data: QByteArray) -> str:
    return base64.b64encode(bytes(data)).decode("ascii")


def _qba(text: str) -> QByteArray:
    try:
        return QByteArray(base64.b64decode(text or ""))
    except (ValueError, TypeError):
        return QByteArray()


class PageWindow(QWidget):
    """A page in its own top-level window (own taskbar button). Closing it brings the page back."""
    close_requested = Signal(str)

    def __init__(self, key: str, title: str, icon: str):
        super().__init__(None, Qt.Window)
        self.key = key
        self.setObjectName(f"window_{key}")
        self.setWindowTitle(f"{title} – {APP_NAME}")
        self.setWindowIcon(theme.icon(icon, theme.ACCENT))
        self.setStyleSheet(f"PageWindow{{background:{theme.BG};}}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.resize(1000, 680)

    def closeEvent(self, e):
        e.ignore()
        self.close_requested.emit(self.key)


class _Placeholder(QWidget):
    def __init__(self, title: str, on_show, on_back):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        self.text = QLabel(f"<b>{title}</b> is open in its own window.", alignment=Qt.AlignCenter)
        lay.addWidget(self.text)
        row = QHBoxLayout()
        row.addStretch(1)
        show = QPushButton(theme.icon("window-restore"), "Show it")
        show.clicked.connect(lambda _checked=False: on_show())        # (Phase 69: a button's "clicked" sends a
        back = QPushButton(theme.icon("dock-window"), "Bring it back here")   # value – it used to arrive as the
        back.clicked.connect(lambda _checked=False: on_back())        # page's name, so nothing happened)
        row.addWidget(show)
        row.addWidget(back)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def set_mode(self, title: str, mode: str):
        self.text.setText(f"<b>{title}</b> is open in its own window." if mode == "window" else
                          f"<b>{title}</b> is shown as a panel in this window.")


class LayoutManager:
    def __init__(self, win):
        self.win = win                     # MainWindow
        self.mode: dict[str, str] = {}     # key -> "window" | "panel"
        self.windows: dict[str, PageWindow] = {}
        self.docks: dict[str, QDockWidget] = {}
        self.placeholders: dict[str, _Placeholder] = {}
        self.on_top: dict[str, bool] = {}
        self._pip: dict | None = None      # state to go back to after picture-in-picture
        self._fs_panel = False             # the Player panel went to a window for full screen
        self._shown = False                # windows appear with the main window (not while starting in the tray)

    # ------------------------------------------------------------ helpers
    def _title(self, key: str) -> tuple[str, str]:
        from .main_window import NAV
        return next((label, icon) for _g, items in NAV for k, label, icon, _d in items if k == key)

    def is_detached(self, key: str) -> bool:
        return key in self.mode

    def holder_of(self, widget) -> str:
        """The page a stack widget stands for (its holder or its placeholder)."""
        for k, ph in self.placeholders.items():
            if ph is widget and k in self.mode:
                return k
        return ""

    def _take_out_of_stack(self, key: str) -> None:
        win = self.win
        holder = win.pages[key]
        idx = win.stack.indexOf(holder)
        if idx < 0:
            return
        current = win.stack.currentWidget() is holder
        title, _i = self._title(key)
        ph = self.placeholders.get(key)
        if ph is None:
            ph = self.placeholders[key] = _Placeholder(title, lambda k=key: self.focus(k),
                                                      lambda k=key: self.attach(k, show=True))
        win.stack.removeWidget(holder)
        win.stack.insertWidget(idx, ph)
        if current:
            win.stack.setCurrentWidget(ph)

    def _put_back_in_stack(self, key: str) -> None:
        win = self.win
        holder = win.pages[key]
        ph = self.placeholders.get(key)
        idx = win.stack.indexOf(ph) if ph is not None else -1
        current = ph is not None and win.stack.currentWidget() is ph
        if idx >= 0:
            win.stack.removeWidget(ph)
        else:
            idx = win.stack.count()
        win.stack.insertWidget(idx, holder)
        if current:
            win.stack.setCurrentWidget(holder)

    def _release(self, key: str) -> None:
        """Take the holder out of its window / panel (they are kept for later)."""
        holder = self.win.pages[key]
        w = self.windows.get(key)
        if w is not None and holder.parent() is w:
            w.layout().removeWidget(holder)
            w.hide()
        d = self.docks.get(key)
        if d is not None and d.widget() is not None and d.widget().widget() is holder:
            d.widget().takeWidget()
            d.hide()

    # ------------------------------------------------------------ moving pages
    def detach(self, key: str, mode: str = "window", show: bool = True) -> None:
        """Move a page into its own window, or into a panel of the main window."""
        if self.mode.get(key) == mode:
            if show:
                self.focus(key)
            return
        win = self.win
        win.page(key)                                        # (built if it wasn't yet)
        holder = win.pages[key]
        if self.is_detached(key):
            self._release(key)
        else:
            self._take_out_of_stack(key)
        title, icon = self._title(key)
        if mode == "window":
            w = self.windows.get(key)
            if w is None:
                w = self.windows[key] = PageWindow(key, title, icon)
                w.close_requested.connect(self._window_closed)
                g = win.geometry()
                w.move(g.x() + 60, g.y() + 60)
            w.layout().addWidget(holder)
            holder.show()
            self._apply_on_top(key)
            if show and (self._shown or win.isVisible()):
                w.show()
                w.raise_()
                w.activateWindow()
        else:
            d = self.docks.get(key)
            if d is None:
                d = self.docks[key] = QDockWidget(title, win)
                d.setObjectName(f"dock_{key}")
                d.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable |
                              QDockWidget.DockWidgetClosable)
                d.visibilityChanged.connect(lambda vis, k=key: self._dock_visibility(k, vis))
                # (in a scroll area: a narrow panel scrolls instead of forcing the main window wider than the screen)
                area = QScrollArea()
                area.setWidgetResizable(True)
                area.setFrameShape(QFrame.NoFrame)
                d.setWidget(area)
                win.addDockWidget(Qt.RightDockWidgetArea, d)
            d.widget().setWidget(holder)
            holder.show()
            d.show()
            d.raise_()
        self.mode[key] = mode
        self.placeholders[key].set_mode(title, mode)
        win.layout_changed()

    def attach(self, key: str, show: bool = False) -> None:
        """Put a page back into the main window."""
        if not self.is_detached(key):
            return
        if key == "player" and self._pip is not None:
            self.pip(False)
            if not self.is_detached(key):
                return
        self._release(key)
        self.mode.pop(key, None)
        self.on_top.pop(key, None)
        self._put_back_in_stack(key)
        holder = self.win.pages[key]
        # Phase 103 (the owner: Downloads, put back, painted over Link Grabber): shown only when it is the page on
        # view – a page put back behind the current one stays hidden, its layout redone (nothing stuck at 0, 0)
        if self.win.stack.currentWidget() is holder:
            holder.show()
        else:
            holder.hide()
        if holder.layout() is not None:
            holder.layout().activate()
        holder.updateGeometry()
        if show:
            self.win.show_page(key)
            self.win.bring_to_front()
        self.win.layout_changed()

    def _window_closed(self, key: str) -> None:
        if key == "player" and self._pip is not None:
            self.pip(False)
        else:
            self.attach(key)

    def _dock_visibility(self, key: str, visible: bool) -> None:
        # the panel's own close button hides it: bring the page back into the main window
        try:
            d = self.docks.get(key)
            if not visible and d is not None and self.mode.get(key) == "panel" and not d.isVisible() \
                    and not self.win.isMinimized() and self.win.isVisible() and not self.win._quitting:
                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, lambda: self._maybe_closed(key))
        except RuntimeError:                     # (the window is being destroyed)
            pass

    def _maybe_closed(self, key: str) -> None:
        try:
            d = self.docks.get(key)
            if d is not None and self.mode.get(key) == "panel" and not d.isVisible() and self.win.isVisible() \
                    and not self.win._quitting:
                self.attach(key)
        except RuntimeError:
            pass

    def focus(self, key: str) -> None:
        mode = self.mode.get(key)
        if mode == "window":
            w = self.windows[key]
            if w.isMinimized():
                w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
            w.show()
            w.raise_()
            w.activateWindow()
        elif mode == "panel":
            d = self.docks[key]
            d.show()
            d.raise_()

    def set_on_top(self, key: str, on: bool) -> None:
        self.on_top[key] = bool(on)
        self._apply_on_top(key)

    def _apply_on_top(self, key: str) -> None:
        w = self.windows.get(key)
        if w is None or self.mode.get(key, "window") != "window":
            return
        on = self.on_top.get(key, False)
        if bool(w.windowFlags() & Qt.WindowStaysOnTopHint) != on:
            vis = w.isVisible()
            w.setWindowFlag(Qt.WindowStaysOnTopHint, on)
            if vis:
                w.show()

    def panel_content(self, key: str):
        d = self.docks.get(key)
        return d.widget().widget() if d is not None and d.widget() is not None else None

    def window_of(self, key: str):
        """The top-level window the page is in right now."""
        return self.win.pages[key].window()

    # ------------------------------------------------------------ the Player
    def pip(self, on: bool) -> None:
        """Picture-in-picture: the Player alone in a small window that stays on top."""
        win = self.win
        if on == (self._pip is not None):
            if on:
                self.focus("player")
            return
        pl = win.page("player")
        if on:
            w = self.windows.get("player")
            self._pip = {"mode": self.mode.get("player"), "on_top": self.on_top.get("player", False),
                         "geometry": w.saveGeometry() if w is not None and self.mode.get("player") == "window"
                         else None, "minimal": pl.minimal, "page": win.current_page()}
            if pl.fullscreen:
                pl.toggle_fullscreen()
            self.detach("player", "window", show=False)
            w = self.windows["player"]
            self.on_top["player"] = True
            self._apply_on_top("player")
            if not pl.minimal:
                pl.toggle_minimal()
            pl.set_pip(True)                              # (only the video now – the window can get small)
            w.show()
            w.raise_()
            self._pip_place()
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self._pip_place)             # (again once the hidden controls left the layout)
        else:
            st, self._pip = self._pip, None
            pl.set_pip(False)
            if pl.minimal != st["minimal"]:
                pl.toggle_minimal()
            if st["mode"] is None:
                self.attach("player")
                if st["page"] == "player":
                    win.show_page("player")
            else:
                self.on_top["player"] = st["on_top"]
                self.detach("player", st["mode"], show=False)
                self._apply_on_top("player")
                if st["mode"] == "window":
                    if st["geometry"] is not None:
                        self.windows["player"].restoreGeometry(st["geometry"])
                    self.focus("player")
        win.layout_changed()

    def _pip_place(self) -> None:
        """Small, in the bottom-right corner of the screen."""
        w = self.windows.get("player")
        if self._pip is None or w is None:
            return
        holder = self.win.pages["player"]
        for x in [w, holder] + holder.findChildren(QWidget):     # (the controls are hidden: let it shrink)
            if x.layout() is not None:
                x.layout().invalidate()
        w.layout().activate()
        scr = (w.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        pw, ph = PIP_SIZE
        w.setGeometry(QRect(scr.right() - pw - 24, scr.bottom() - ph - 24, pw, ph))

    @property
    def in_pip(self) -> bool:
        return self._pip is not None

    def player_fullscreen(self, fullscreen: bool) -> bool:
        """Full screen for a detached Player. Returns False when the Player is in the main window (the main
        window then does it, as before)."""
        mode = self.mode.get("player")
        if mode is None:
            return False
        if mode == "panel" and fullscreen:
            self._fs_panel = True
            self.detach("player", "window")                # (a panel can't be full screen on its own)
        w = self.windows.get("player")
        if w is None:
            return True
        if fullscreen:
            self._fs_was_max = w.isMaximized()
            w.showFullScreen()
        else:
            w.showMaximized() if getattr(self, "_fs_was_max", False) else w.showNormal()
            if self._fs_panel:
                self._fs_panel = False
                self.detach("player", "panel")
        return True

    # ------------------------------------------------------------ start / save / reset
    def main_shown(self) -> None:
        """The main window appeared: show the page windows that were waiting for it."""
        if self._shown:
            return
        self._shown = True
        for k, m in self.mode.items():
            if m == "window":
                self.windows[k].show()

    def save(self) -> dict:
        win = self.win
        detached = {}
        modes = dict(self.mode)
        if self._pip is not None:                        # (remember how it was before picture-in-picture)
            if self._pip["mode"] is None:
                modes.pop("player", None)
            else:
                modes["player"] = self._pip["mode"]
        for k, m in modes.items():
            entry = {"mode": m, "on_top": self.on_top.get(k, False)}
            if k == "player" and self._pip is not None:
                entry["on_top"] = self._pip["on_top"]
                if self._pip["geometry"] is not None:
                    entry["geometry"] = _b64(self._pip["geometry"])
            elif m == "window" and k in self.windows:
                entry["geometry"] = _b64(self.windows[k].saveGeometry())
            detached[k] = entry
        page = win.current_page()
        if self._pip is not None:
            page = self._pip["page"] or page
        return {"geometry": _b64(win.saveGeometry()), "state": _b64(win.saveState()),
                "page": page, "detached": detached}

    def restore(self, data: dict) -> str:
        """Put everything back as saved. Returns the page to show ("" = the default)."""
        win = self.win
        if not isinstance(data, dict) or not data:
            return ""
        keys = set(win.pages)
        try:
            if data.get("geometry"):
                win.restoreGeometry(_qba(data["geometry"]))
            for k, e in (data.get("detached") or {}).items():
                if k in keys and isinstance(e, dict) and e.get("mode") in ("window", "panel"):
                    self.on_top[k] = bool(e.get("on_top"))
                    self.detach(k, e["mode"], show=False)
                    if e["mode"] == "window" and e.get("geometry"):
                        self.windows[k].restoreGeometry(_qba(e["geometry"]))
            if data.get("state"):
                win.restoreState(_qba(data["state"]))
            self._fit_on_screen()
        except Exception:  # noqa: BLE001 - a broken saved layout must never stop the app
            import logging
            logging.getLogger(__name__).exception("couldn't restore the window layout")
            self.reset()
            return ""
        page = data.get("page")
        return page if page in keys else ""

    def _fit_on_screen(self) -> None:
        """A window saved on a screen that is gone (laptop without its second monitor) comes back to view."""
        screens = [s.availableGeometry() for s in QGuiApplication.screens()]
        if not screens:
            return
        for w in [self.win] + list(self.windows.values()):
            g = w.frameGeometry()
            if not any(s.intersects(g) for s in screens):
                s = screens[0]
                w.move(s.x() + 40, s.y() + 40)
                if w.width() > s.width() or w.height() > s.height():
                    w.resize(min(w.width(), s.width() - 80), min(w.height(), s.height() - 80))

    def reset(self) -> None:
        """Everything back into the main window, default size, centred."""
        if self._pip is not None:
            self._pip["mode"] = None
            self.pip(False)
        for k in list(self.mode):
            self.attach(k)
        win = self.win
        if win.isFullScreen() or win.isMaximized():
            win.showNormal()
        scr = (win.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        w, h = min(1320, scr.width() - 40), min(820, scr.height() - 40)
        win.setGeometry(scr.x() + (scr.width() - w) // 2, scr.y() + (scr.height() - h) // 2, w, h)
        if win.s.menu_hidden:
            win.set_menu_hidden(False)                          # (Phase 138: the side menu too)
        win.layout_changed()
