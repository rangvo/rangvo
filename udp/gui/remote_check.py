"""Phase 95 – Settings → Remote → "Check the remote": each thing the phone needs, ✓ or ✗ in plain words, and the
fix as a button beside it (see udp/lan_check.py). The checks run in the background, only once the Remote section is
on screen (Phase 95.1: they used to start with every Settings window), and start no program."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import lan_check
from . import theme


class RemoteCheck(QFrame):
    def __init__(self, settings, window=None, parent=None):
        super().__init__(parent, objectName="wsDock")
        self.s = settings                    # (the dialog's copy – kept in step with the window's own)
        self.window = window                 # MainWindow (apply_remote, remote, s) – None in a bare dialog
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        t = QLabel("<b>Check the remote</b>")
        head.addWidget(t)
        head.addStretch(1)
        self.again = QPushButton(theme.icon("refresh"), "Check again")
        self.again.clicked.connect(self.run)
        head.addWidget(self.again)
        lay.addLayout(head)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        lay.addLayout(self.rows)
        self.busy = QLabel("Checking…", objectName="hint", wordWrap=True)
        lay.addWidget(self.busy)
        self.results: list[dict] = []
        self._ran = False

    def showEvent(self, e):                                  # (Phase 95.1: checked when it is seen, not before)
        super().showEvent(e)
        if not self._ran:
            self._ran = True
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self.run)

    # ------------------------------------------------------------- the check
    def _live(self):
        return getattr(self.window, "s", None) or self.s

    def _running(self) -> bool:
        return getattr(self.window, "remote", None) is not None

    def run(self):
        from .bridge import run_in_thread
        self.busy.setText("Checking…")
        self.busy.show()
        self.again.setEnabled(False)
        live = self._live()
        running = self._running()
        run_in_thread(lambda: lan_check.diagnose(live, running), self.show_results,
                      lambda msg: self.show_results([{"ok": None, "text": f"The check didn't run: {msg}",
                                                      "fix": ""}]))

    def show_results(self, results: list[dict]):
        self.results = results
        self.again.setEnabled(True)
        self.busy.hide()
        while self.rows.count():
            it = self.rows.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        for r in results:
            self.rows.addWidget(self._row(r))
            if r.get("ip"):
                from .. import remote
                remote.PREFERRED_IP = r["ip"]
                fn = getattr(self, "address_found", None)
                if fn is not None:
                    fn()

    def _row(self, r: dict) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        mark = QLabel()
        name, colour = (("check-circle", theme.OK) if r["ok"] else ("close-circle", theme.ERR) if r["ok"] is False
                        else ("help-circle-outline", theme.MUTED))
        theme.icon_pixmap(mark, name, colour, size=16)
        mark.setAlignment(Qt.AlignTop)
        h.addWidget(mark)
        text = QLabel(r["text"], wordWrap=True, textInteractionFlags=Qt.TextSelectableByMouse)
        h.addWidget(text, 1)
        for label, key in self._fixes(r):
            b = QPushButton(label, objectName="primary" if key in ("private", "firewall") else "")
            b.clicked.connect(lambda _c=False, k=key, rr=r: self.fix(k, rr))
            h.addWidget(b, 0, Qt.AlignTop)
        return w

    @staticmethod
    def _fixes(r: dict) -> list[tuple[str, str]]:
        f = r.get("fix", "")
        if f == "private":
            return [("Make it my home network", "private"), ("Trust it in Rangvo only", "trust")]
        if f == "firewall":
            return [("Allow through Windows Firewall", "firewall")]
        if f == "restart":
            return [("Start it again", "restart")]
        return []

    # ------------------------------------------------------------- fixes
    def fix(self, key: str, r: dict):
        from .bridge import run_in_thread
        live = self._live()
        net = r.get("net", "")
        if key == "trust":
            for s in {id(self.s): self.s, id(live): live}.values():
                if net and net not in s.lan_trusted:
                    s.lan_trusted = list(s.lan_trusted) + [net]
            self._save_live()
            self._restart_remote()
            self.run()
            return
        if key == "restart":
            self._restart_remote()
            self.run()
            return
        if key == "private":                         # Windows' own setting – its own screen
            ok = lan_check.open_network_settings()
            self.busy.setText("Windows' network settings are open: choose this network, set it to <b>Private</b>, "
                              "then press Check again." if ok else
                              "Windows' network settings couldn't be opened – you can trust the network in Rangvo "
                              "only instead.")
            self.busy.show()
            return
        if r.get("blocks"):                          # a Block rule: Windows' own list of allowed apps undoes it
            ok = lan_check.open_firewall_apps()
            self.busy.setText("Windows' list of allowed apps is open: press <b>Change settings</b>, tick "
                              "<b>Private</b> for this app, then press Check again." if ok else
                              "Windows Firewall's list couldn't be opened.")
            self.busy.show()
            return
        self.busy.setText("Windows asks for permission – answer Yes in its window…")
        self.busy.show()
        public_too = bool(live.lan_trusted)

        def job():
            return lan_check.allow_firewall(live.remote_port, public_too)

        def done(ok):
            if not ok:
                self.busy.setText("Windows didn't make the change (the permission was refused).")
            else:
                self._restart_remote()
                self.run()
        run_in_thread(job, done, lambda msg: self.busy.setText(f"That didn't work: {msg}"))

    def _save_live(self):
        try:
            from .. import config
            config.save(self._live())
        except Exception:  # noqa: BLE001
            pass

    def _restart_remote(self):
        w = self.window
        if w is not None and hasattr(w, "apply_remote"):
            try:
                w.apply_remote(restart=True)
            except Exception:  # noqa: BLE001
                pass
