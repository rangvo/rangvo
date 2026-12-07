"""Phase 83 – the buttons that help with an error (the plain words come from udp/explain.py).

`available(h, ctx)` – the actions of a Help this place can really do (ctx holds the place's own callbacks:
retry, refresh_link, choose_folder, redownload, open_page). The actions every window can do by itself:
settings:<section>, open:<uri>, update_ytdlp, report.

`run(action, parent, ctx)` – do it. `help_box(parent, h, ctx)` – the "What went wrong" window: the plain words,
the buttons that help, and the original message under Show Details."""
from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from ..explain import Help

GLOBAL = ("settings:", "open:")
SELF_DONE = ("update_ytdlp", "report")


def can(action: str, ctx: dict | None = None) -> bool:
    ctx = ctx or {}
    if action.startswith(GLOBAL) or action in SELF_DONE:
        return True
    return callable(ctx.get(action))


def available(h: Help | None, ctx: dict | None = None) -> list[tuple[str, str]]:
    if h is None:
        return []
    return [(a, label) for a, label in h.actions if can(a, ctx)]


def _main_window(parent: QWidget | None):
    w = parent.window() if parent is not None else None
    if w is not None and hasattr(w, "open_settings"):
        return w
    for t in QApplication.topLevelWidgets():
        if hasattr(t, "open_settings") and hasattr(t, "show_page"):
            return t
    return None


def open_uri(uri: str) -> bool:
    return QDesktopServices.openUrl(QUrl(uri))


def run(action: str, parent: QWidget | None, ctx: dict | None = None) -> bool:
    """Do one helping action. Returns False when it couldn't be done here."""
    ctx = ctx or {}
    if action.startswith("open:"):
        return open_uri(action[5:])
    if action.startswith("settings:"):
        w = _main_window(parent)
        if w is None:
            return False
        w.open_settings(action[9:])
        return True
    if action == "report":
        w = _main_window(parent)
        if w is None:
            return False
        w.open_settings("Updates & health")
        return True
    if action == "update_ytdlp":
        return _update_ytdlp(parent)
    fn = ctx.get(action)
    if callable(fn):
        fn()
        return True
    return False


def _update_ytdlp(parent):
    from .. import engines
    from .bridge import run_in_thread
    w = _main_window(parent)
    if w is not None and hasattr(w, "statusBar"):
        w.statusBar().showMessage("Updating yt-dlp…", 60000)

    def done(r):
        ok, msg = r
        if w is not None and hasattr(w, "statusBar"):
            w.statusBar().clearMessage()
        if ok:
            QMessageBox.information(parent, "yt-dlp updated",
                                    "yt-dlp is up to date now. Restart Rangvo, then try the download again.")
        else:
            QMessageBox.warning(parent, "yt-dlp", msg)

    def fail(e):
        if w is not None and hasattr(w, "statusBar"):
            w.statusBar().clearMessage()
        from ..explain import plain
        QMessageBox.warning(parent, "yt-dlp", "The update didn't work: " + plain(e))
    run_in_thread(lambda: engines.py_update("ytdlp"), done, fail)
    return True


def help_box(parent: QWidget | None, h: Help, ctx: dict | None = None, name: str = "") -> str:
    """The "What went wrong" window. Returns the action chosen ("" for Close) – after doing it."""
    ctx = ctx or {}
    import html
    box = QMessageBox(QMessageBox.Warning, "What went wrong", f"<b>{html.escape(h.title)}</b>", parent=parent)
    box.setInformativeText(h.text + (f"\n\n{name}" if name else ""))
    if h.raw and h.raw != h.text:
        box.setDetailedText(h.raw)
    buttons = {}
    for action, label in available(h, ctx):
        b = box.addButton(label, QMessageBox.AcceptRole)
        if not buttons:
            box.setDefaultButton(b)                        # (the main one: Enter)
        buttons[b] = action
    box.addButton("Close", QMessageBox.RejectRole)
    box.exec()
    action = buttons.get(box.clickedButton(), "")
    if action:
        run(action, parent, ctx)
    return action
