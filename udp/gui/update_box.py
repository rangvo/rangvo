"""31 Dec 2026 – Settings → Updates & health → "Rangvo itself": my version, a look at GitHub when asked, what is new, one button.
The work is in udp/self_update.py."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from .. import HOME_PAGE, RELEASE, __version__
from .. import self_update as su
from . import theme
from .bridge import run_in_thread


class UpdateBox(QWidget):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.found: su.Update | None = None
        self._stop = threading.Event()
        self._told = ("", 0.0)
        self.busy = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 6)
        lay.addWidget(QLabel("<b>Rangvo itself</b>"))
        self.state = QLabel(f"You have Rangvo {RELEASE} (build {__version__}).", wordWrap=True)
        self.state.setTextFormat(Qt.PlainText)
        lay.addWidget(self.state)
        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.setMinimumHeight(150)
        self.notes.setMaximumHeight(220)
        self.notes.hide()
        lay.addWidget(self.notes)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        self.look_b = QPushButton(theme.icon("refresh"), "Check for a new Rangvo")
        self.look_b.setToolTip("Asks GitHub for the newest version")
        self.look_b.clicked.connect(self.look)
        self.go_b = QPushButton(theme.icon("download-outline"), "Update")
        self.go_b.clicked.connect(self.go)
        self.stop_b = QPushButton(theme.icon("close"), "Stop")
        self.stop_b.clicked.connect(self._stop.set)
        self.now_b = QPushButton(theme.icon("restart"), "Restart into the new version")
        self.now_b.clicked.connect(self.change_over)
        self.page_b = QPushButton(theme.icon("open-in-new"), "Open the download page")
        self.page_b.clicked.connect(self.open_page)
        for b in (self.look_b, self.go_b, self.stop_b, self.now_b, self.page_b):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        for b in (self.go_b, self.stop_b, self.now_b, self.page_b):
            b.hide()
        self._tick = QTimer(self, interval=150, timeout=self._show_told)
        if su.kind() == "source":
            self.state.setText(f"You have Rangvo {RELEASE} (build {__version__}), run from its source code. This copy isn't updated here: fetch the "
                               "new source code from GitHub (git pull, or the source zip of a release) and run setup.bat again.")
            self.look_b.hide()
            self.page_b.show()
        elif r := su.ready():
            self._ready(r)

    # ------------------------------------------------------------ look
    def look(self):
        self.look_b.setEnabled(False)
        self.go_b.hide()
        self.page_b.hide()
        self.state.setText("Asking GitHub…")
        proxy = getattr(self.s, "proxy", "") or ""

        def done(up):
            if not self._alive():
                return
            self.look_b.setEnabled(True)
            self.found = up
            self.notes.setVisible(up is not None)
            if up is None:
                self.state.setText(f"You have the newest Rangvo: {RELEASE} (build {__version__}).")
                return
            self.state.setText(f"New: Rangvo {up.release or up.version} (build {up.version}{', ' + up.date if up.date else ''}). You have {RELEASE} "
                               f"(build {__version__}). Only what has changed is downloaded – at most {up.zip['size'] / 1e6:.0f} MB. Your settings, "
                               "library and downloads stay as they are.")
            self.notes.setMarkdown(up.notes or "No notes came with this version.")
            self.go_b.show()
            self.page_b.show()
        run_in_thread(lambda: su.check(proxy), done, self._failed)

    def _alive(self) -> bool:
        try:
            self.objectName()
            return True
        except RuntimeError:                                     # (the window was closed while the work ran)
            return False

    def _failed(self, msg: str):
        if not self._alive():
            return
        self.busy = False
        self._tick.stop()
        self.bar.hide()
        self.stop_b.hide()
        self.look_b.show()
        self.look_b.setEnabled(True)
        self.go_b.setVisible(self.found is not None)
        self.page_b.show()
        self.state.setText(msg)

    # ------------------------------------------------------------ fetch
    def go(self):
        up = self.found
        if up is None or self.busy:
            return
        self.busy = True
        self._stop.clear()
        for b in (self.look_b, self.go_b, self.page_b):
            b.hide()
        self.stop_b.show()
        self.bar.setValue(0)
        self.bar.show()
        self._told = ("Starting…", 0.0)
        self._tick.start()
        proxy = getattr(self.s, "proxy", "") or ""

        def tell(text, part):
            self._told = (text, part)

        def work():
            try:
                return su.prepare(up, proxy=proxy, tell=tell, stop=self._stop.is_set)
            except su.Stopped:
                raise su.UpdateError("Stopped. Nothing was changed; Update goes on where it was.") from None

        def done(r):
            if not self._alive():
                return
            self.busy = False
            self._tick.stop()
            self.bar.hide()
            self.stop_b.hide()
            self._ready(r)
        run_in_thread(work, done, self._failed)

    def _show_told(self):
        self.state.setText(self._told[0])
        self.bar.setValue(int(1000 * self._told[1]))

    # ------------------------------------------------------------ change over
    def _ready(self, r: dict):
        self.look_b.hide()
        self.go_b.hide()
        self.now_b.show()
        self.state.setText(f"Rangvo {r.get('release') or r['version']} is here and checked. Rangvo closes, changes over and starts again – about "
                           "half a minute. If the new version doesn't start, this one comes back by itself.")
        if r.get("notes"):
            self.notes.setMarkdown(r["notes"])
            self.notes.show()

    def change_over(self):
        win = next((w for w in self._windows() if hasattr(w, "quit_app")), None)
        busy = win is not None and _at_work(win)
        if busy and QMessageBox.question(self, "Restart Rangvo", busy + " Restart now? Downloads go on afterwards.") != QMessageBox.Yes:
            return
        try:
            if win is not None and not win.quit_app():           # (something unsaved: the user said no)
                return
            su.change_over()
        except (su.UpdateError, OSError) as e:
            if self._alive():
                self.state.setText(str(e))

    @staticmethod
    def _windows():
        from PySide6.QtWidgets import QApplication
        return QApplication.topLevelWidgets()

    def open_page(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl(self.found.page if self.found else HOME_PAGE + "/releases"))


def _at_work(win) -> str:
    """What is still running, in words – or ""."""
    try:
        n = int(win.m.active_count())
    except Exception:  # noqa: BLE001 – (never in the way of an update)
        n = 0
    return f"{n} download(s) are running." if n else ""
