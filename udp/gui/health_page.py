"""Settings → Updates & health (Phase 45): what the app is built with, the two updaters in one place, where the
space goes, and a previewed clean-up of the app's own leftovers (udp/health.py).
Phase 77: Your PC (udp/hardware.py), crash reports and the report for the developer (udp/crash.py), the start time."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .. import health
from . import theme
from .bridge import run_in_thread


def _alive(w) -> bool:
    try:
        w.objectName()
        return True
    except RuntimeError:          # the dialog was closed while the work ran
        return False


class HealthPage(QWidget):
    def __init__(self, settings, converter=None, parent=None):
        super().__init__(parent)
        self.s = settings
        self.converter = converter
        self.found: list[health.Leftover] = []
        lay = QVBoxLayout(self)

        from .update_box import UpdateBox                    # 31 Dec 2026: Rangvo itself
        self.update_box = UpdateBox(settings, self)
        lay.addWidget(self.update_box)
        lay.addWidget(QLabel("<b>What the app is built with</b>"))
        self.comp = QTreeWidget()
        self.comp.setHeaderLabels(["Part", "Version", "Notes"])
        self.comp.setRootIsDecorated(False)
        self.comp.setMinimumHeight(230)
        lay.addWidget(self.comp)
        row = QHBoxLayout()
        self.recheck_b = QPushButton(theme.icon("refresh"), "Check again")
        self.recheck_b.clicked.connect(self.load_components)
        self.yt_b = QPushButton(theme.icon("download-outline"), "Update yt-dlp")
        self.yt_b.setToolTip("Update yt-dlp")
        self.yt_b.clicked.connect(lambda: self._update("yt-dlp"))
        self.gd_b = QPushButton(theme.icon("download-outline"), "Update gallery-dl")
        self.gd_b.clicked.connect(lambda: self._update("gallery-dl"))
        for b in (self.recheck_b, self.yt_b, self.gd_b):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.upd_msg = QLabel("", wordWrap=True)
        lay.addWidget(self.upd_msg)

        lay.addWidget(QLabel("<b>Where the space goes</b> (the app's own data folder)"))
        self.store = QTreeWidget()
        self.store.setHeaderLabels(["What", "Size"])
        self.store.setRootIsDecorated(False)
        self.store.setMinimumHeight(170)
        self.store.itemDoubleClicked.connect(self._open_folder)
        lay.addWidget(self.store)

        lay.addWidget(QLabel("<b>Leftovers</b> – temporary files from a crash or power cut, and unfinished "
                             "conversions. Only the app's own leftovers are listed; your downloads are never "
                             "touched.", wordWrap=True))
        row = QHBoxLayout()
        self.find_b = QPushButton(theme.icon("magnify"), "Find leftovers")
        self.find_b.clicked.connect(self.find_leftovers)
        self.clean_b = QPushButton(theme.icon("broom"), "Clean up")
        self.clean_b.setEnabled(False)
        self.clean_b.clicked.connect(self.clean_up)
        row.addWidget(self.find_b)
        row.addWidget(self.clean_b)
        row.addStretch(1)
        lay.addLayout(row)
        self.left = QTreeWidget()
        self.left.setHeaderLabels(["Leftover", "Size", "Kind"])
        self.left.setRootIsDecorated(False)
        self.left.setMinimumHeight(120)
        lay.addWidget(self.left)
        self.left_msg = QLabel("", wordWrap=True)
        lay.addWidget(self.left_msg)

        # Phase 77 – this PC, and what happened when the app crashed (all on this PC; nothing is sent)
        lay.addWidget(QLabel("<b>Your PC</b>"))
        self.pc_msg = QLabel("Checking…", wordWrap=True)
        self.pc_msg.setTextFormat(Qt.RichText)
        lay.addWidget(self.pc_msg)
        lay.addWidget(QLabel("<b>Crash reports</b> – written on this PC when the app crashes; nothing is sent "
                             "anywhere. The report for the developer packs them with the log and the settings "
                             "(keys and passwords left out) into one zip, for you to send if you want to.",
                             wordWrap=True))
        row = QHBoxLayout()
        self.crash_b = QPushButton(theme.icon("folder-open-outline"), "Open the folder")
        self.crash_b.clicked.connect(self._open_crash_folder)
        self.report_b = QPushButton(theme.icon("package-variant-closed"), "Make a report for the developer…")
        self.report_b.clicked.connect(self.make_report)
        row.addWidget(self.crash_b)
        row.addWidget(self.report_b)
        row.addStretch(1)
        lay.addLayout(row)
        self.crash_msg = QLabel("", wordWrap=True)
        lay.addWidget(self.crash_msg)
        self.pc_summary = ""

        self._loaded = False

    def showEvent(self, e):                     # load on first view: starting the programs takes a moment
        super().showEvent(e)
        if not self._loaded:
            self._loaded = True
            self.load_components()
            self.load_storage()
            self.load_pc()
            self.show_crashes()

    # ------------------------------------------------------------ Phase 77: your PC, crash reports
    def load_pc(self):
        from .. import hardware
        scr = self.screen().availableGeometry() if self.screen() else None
        size = (scr.width(), scr.height()) if scr else (0, 0)
        folder = getattr(self.s, "download_dir", "") or ""

        def done(pc):
            if not _alive(self.pc_msg):
                return
            self.pc_summary = hardware.summary(pc)
            tips, _preset = hardware.advice(pc)
            mark = {"ok": "✓", "note": "•", "warn": "⚠"}
            lines = [f"<b>{self.pc_summary or 'Not known'}</b>"]
            if pc.cpu:
                lines.append(pc.cpu)
            lines += [f"{mark[lv]} {t}" for lv, t in tips]
            self.pc_msg.setText("<br>".join(lines))

        def fail(msg):
            if _alive(self.pc_msg):
                self.pc_msg.setText(f"Couldn't check: {msg}")
        run_in_thread(lambda: hardware.detect(folder, screen=size), done, fail)

    def show_crashes(self):
        from .. import crash
        try:
            reps = crash.reports()
        except OSError:
            reps = []
        crashes = sum(1 for r in reps if crash.was_crash(r))
        rest = len(reps) - crashes
        text = (f"{len(reps)} report(s) kept: {crashes} crash(es)"
                + (f", {rest} run(s) that didn't close normally." if rest else ".") if reps else "No crash reports.")
        if crash.startup_seconds:
            text += f"  The app started in {crash.startup_seconds:.1f} s this time."
        self.crash_msg.setText(text)

    def _open_crash_folder(self):
        from .. import crash, system
        system.open_path(str(crash.crash_dir()))

    def make_report(self, folder: str | None = None):
        """The zip for the developer – onto the Desktop (or `folder`); its folder opens."""
        from .. import crash
        if folder is None:
            desk = os.path.join(os.path.expanduser("~"), "Desktop")
            folder = desk if os.path.isdir(desk) else os.path.expanduser("~")
        self.report_b.setEnabled(False)

        def done(path):
            if not _alive(self.crash_msg):
                return
            self.report_b.setEnabled(True)
            self.crash_msg.setText(f"Made {os.path.basename(path)} in {folder}. Look inside before you send it; "
                                   "nothing was sent.")
            self.last_report = path
            from PySide6.QtGui import QGuiApplication
            if QGuiApplication.platformName() not in ("offscreen", "minimal"):
                from .. import system
                system.open_path(folder)

        def fail(msg):
            if _alive(self.crash_msg):
                self.report_b.setEnabled(True)
                self.crash_msg.setText(f"Couldn't make the report: {msg}")
        run_in_thread(lambda: crash.tester_report(folder, self.pc_summary), done, fail)

    # ------------------------------------------------------------ components
    def load_components(self):
        self.comp.clear()
        QTreeWidgetItem(self.comp, ["Checking…", "", ""])
        self.recheck_b.setEnabled(False)

        def done(items):
            if not _alive(self.comp):
                return
            self.recheck_b.setEnabled(True)
            self.comp.clear()
            for c in items:
                it = QTreeWidgetItem(self.comp, [c.name, c.version, c.detail])
                icon = "check-circle-outline" if c.ok else ("information-outline" if c.optional else "alert-outline")
                it.setIcon(0, theme.icon(icon))
                it.setToolTip(2, c.detail)
            for i in range(2):
                self.comp.resizeColumnToContents(i)

        def fail(msg):
            if _alive(self.comp):
                self.recheck_b.setEnabled(True)
                self.comp.clear()
                QTreeWidgetItem(self.comp, ["Couldn't check", "", msg])
        run_in_thread(health.components, done, fail)

    def _update(self, which: str):
        from .. import engines                  # Phase 74: the version in use first is remembered (Roll back)
        eid = "ytdlp" if which == "yt-dlp" else "gallerydl"

        def fn():
            return engines.py_update(eid)
        self.yt_b.setEnabled(False)
        self.gd_b.setEnabled(False)            # one update at a time
        self.upd_msg.setText(f"Updating {which}…")

        def done(r):
            if not _alive(self.upd_msg):
                return
            self.yt_b.setEnabled(True)
            self.gd_b.setEnabled(True)
            self.upd_msg.setText(str(r[1])[:200])
            self.load_components()

        def fail(msg):
            if _alive(self.upd_msg):
                self.yt_b.setEnabled(True)
                self.gd_b.setEnabled(True)
                self.upd_msg.setText(f"Update failed: {msg}")
        run_in_thread(fn, done, fail)

    # ------------------------------------------------------------ storage
    def load_storage(self):
        self.store.clear()
        QTreeWidgetItem(self.store, ["Measuring…", ""])

        def done(rows):
            if not _alive(self.store):
                return
            self.store.clear()
            total = 0
            for label, folder, size in rows:
                it = QTreeWidgetItem(self.store, [label, health.human(size)])
                it.setData(0, Qt.UserRole, folder)
                it.setToolTip(0, folder + "\n(double-click to open)")
                it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
                total += size
            t = QTreeWidgetItem(self.store, ["Total", health.human(total)])
            f = t.font(0)
            f.setBold(True)
            t.setFont(0, f)
            t.setFont(1, f)
            t.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.store.resizeColumnToContents(0)

        def fail(msg):
            if _alive(self.store):
                self.store.clear()
                QTreeWidgetItem(self.store, ["Couldn't measure", msg])
        run_in_thread(health.storage, done, fail)

    def _open_folder(self, item, _col):
        folder = item.data(0, Qt.UserRole)
        if folder and os.path.isdir(folder):
            from .. import system
            system.open_path(folder)

    # ------------------------------------------------------------ leftovers
    def _jobs_and_folders(self):
        jobs = list(self.converter.list_jobs()) if self.converter is not None else []
        folders = {self.s.download_dir, getattr(self.s, "converter_output_dir", "")}
        for j in jobs:
            if j.output:
                folders.add(os.path.dirname(j.output))
        return jobs, [f for f in folders if f and os.path.isdir(f)]

    def find_leftovers(self):
        self.find_b.setEnabled(False)
        self.clean_b.setEnabled(False)
        self.left.clear()
        self.left_msg.setText("Looking…")
        jobs, folders = self._jobs_and_folders()

        def done(found):
            if not _alive(self.left):
                return
            self.find_b.setEnabled(True)
            self.found = found
            self.left.clear()
            for lo in found:
                kind = "Temporary" if lo.what == "temp" else "Unfinished conversion"
                it = QTreeWidgetItem(self.left, [os.path.basename(lo.path), health.human(lo.size), kind])
                it.setToolTip(0, lo.path)
            self.left.resizeColumnToContents(0)
            total = sum(lo.size for lo in found)
            self.left_msg.setText(f"{len(found)} leftover(s), {health.human(total)} in all." if found
                                  else "Nothing to clean up.")
            self.clean_b.setEnabled(bool(found))

        def fail(msg):
            if _alive(self.left):
                self.find_b.setEnabled(True)
                self.left_msg.setText(f"Couldn't look: {msg}")
        run_in_thread(lambda: health.find_leftovers(jobs, folders), done, fail)

    def clean_up(self):
        if not self.found:
            return
        total = sum(lo.size for lo in self.found)
        if QMessageBox.question(self, "Clean up", f"Delete these {len(self.found)} leftover(s) "
                                f"({health.human(total)})?") != QMessageBox.Yes:
            return
        found, self.found = self.found, []
        self.clean_b.setEnabled(False)
        self.find_b.setEnabled(False)

        def done(r):
            if not _alive(self.left):
                return
            n, freed, problems = r
            self.find_b.setEnabled(True)
            self.left.clear()
            msg = f"Removed {n}, freed {health.human(freed)}."
            if problems:
                msg += f" {len(problems)} couldn't be removed (still in use?): " + "; ".join(problems[:3])
            self.left_msg.setText(msg)
            self.load_storage()

        def fail(msg):
            if _alive(self.left):
                self.find_b.setEnabled(True)
                self.left_msg.setText(f"Clean-up failed: {msg}")
        run_in_thread(lambda: health.remove(found), done, fail)
