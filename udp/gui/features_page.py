"""Settings → Features & engines (Phase 74): which feature packs the app shows, what each still needs and getting it
while you work, the shared engines (versions, the update rule, Update / Roll back / Remove), and the disk each part
uses. The same page is the first-run question (FeaturesDialog) when nobody chose yet.

New controls only, in the app's present look (the owner, 7 Nov 2026: no UI redesign)."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import engines, packs
from . import theme
from .bridge import init_ui_relay, run_in_thread


def _alive(w) -> bool:
    try:
        w.objectName()
        return True
    except RuntimeError:
        return False


class _Line(QObject):
    text = Signal(str)
    frac = Signal(float)


class FeaturesPage(QWidget):
    packs_changed = Signal()        # the ticks changed (the dialog's copy of the settings has them)
    installed = Signal()            # something was installed / rolled back / removed

    def __init__(self, settings, parent=None, first_run: bool = False):
        super().__init__(parent)
        init_ui_relay()
        self.s = settings
        self.first_run = first_run
        self._stop: threading.Event | None = None
        self._busy = False
        self._online: dict[str, str] = {}
        self.line = _Line(self)
        lay = QVBoxLayout(self)

        # ---------------------------------------------------------------- packs
        lay.addWidget(QLabel("<b>Feature packs</b> – the parts of the app you use. A pack you don't tick leaves the "
                             "sidebar; you can add it back any time (nothing you made is lost).", wordWrap=True))
        row = QHBoxLayout()
        row.addWidget(QLabel("Start from"))
        self.preset = QComboBox()
        for key, (name, members) in packs.PRESETS.items():
            self.preset.addItem(f"{name}  ({', '.join(packs.BY_ID[m].name for m in members if m != 'core')})"
                                if key != "everything" else "Everything", key)
        self.preset.addItem("Custom (tick below)", "custom")
        self.preset.activated.connect(self._preset_picked)
        row.addWidget(self.preset, 1)
        lay.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Pack", "What it is for", "State", "Size"])
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumHeight(220)
        self.items: dict[str, QTreeWidgetItem] = {}
        for p in packs.PACKS:
            it = QTreeWidgetItem(self.tree, [p.name, p.what, "", f"~{p.mb} MB"])
            it.setData(0, Qt.UserRole, p.id)
            it.setToolTip(1, p.what)
            it.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
            flags = it.flags() | Qt.ItemIsUserCheckable
            if p.core:
                flags &= ~Qt.ItemIsEnabled
            it.setFlags(flags)
            self.items[p.id] = it
        self._set_ticks(packs.chosen(self.s))
        self.tree.itemChanged.connect(self._ticked)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(2, QHeaderView.Stretch)            # (the state is what matters most)
        h.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tree.setColumnWidth(0, 140)
        self.tree.setColumnWidth(1, 300)
        lay.addWidget(self.tree)
        row = QHBoxLayout()
        self.get_b = QPushButton(theme.icon("download-outline"), "Get what the ticked packs need")
        self.get_b.setToolTip("Get the ticked packs")
        self.get_b.clicked.connect(self.get_missing)
        self.stop_b = QPushButton(theme.icon("stop-circle-outline"), "Stop")
        self.stop_b.setEnabled(False)
        self.stop_b.clicked.connect(self._stop_now)
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setVisible(False)
        row.addWidget(self.get_b)
        row.addWidget(self.stop_b)
        row.addWidget(self.prog, 1)
        lay.addLayout(row)
        self.msg = QLabel("", wordWrap=True)
        self.msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.msg)
        self.line.text.connect(lambda t: _alive(self.msg) and self.msg.setText(t[-300:]))
        self.line.frac.connect(lambda f: _alive(self.prog) and self.prog.setValue(int(f * 100)))

        if first_run:
            self.engines_tree = None
            self.disk = None
            self._loaded = True
            self.refresh_states()
            return

        # ---------------------------------------------------------------- engines
        lay.addWidget(QLabel("<b>Shared engines</b> – installed once, used by every pack that needs them. Only "
                             "tested versions are installed; the one used before is kept for Roll back.",
                             wordWrap=True))
        self.engines_tree = QTreeWidget()
        self.engines_tree.setHeaderLabels(["Engine", "Version", "Used by", "State"])
        self.engines_tree.setRootIsDecorated(False)
        self.engines_tree.setMinimumHeight(190)
        self.engines_tree.itemSelectionChanged.connect(self._engine_buttons)
        eh = self.engines_tree.header()
        eh.setStretchLastSection(False)
        eh.setSectionResizeMode(3, QHeaderView.Stretch)
        lay.addWidget(self.engines_tree)
        row = QHBoxLayout()
        self.e_get = QPushButton(theme.icon("download-outline"), "Get")
        self.e_get.setToolTip("Install the selected engine")
        self.e_upd = QPushButton(theme.icon("update"), "Update")
        self.e_upd.setToolTip("Update")
        self.e_back = QPushButton(theme.icon("undo-variant"), "Roll back")
        self.e_back.setToolTip("Roll back")
        self.e_rm = QPushButton(theme.icon("delete-outline"), "Remove")
        self.e_rm.setToolTip("Remove engine")
        self.e_check = QPushButton(theme.icon("refresh"), "Check for updates")
        self.e_check.setToolTip("Check for updates")
        self.e_get.clicked.connect(lambda: self._engine_action("get"))
        self.e_upd.clicked.connect(lambda: self._engine_action("update"))
        self.e_back.clicked.connect(lambda: self._engine_action("back"))
        self.e_rm.clicked.connect(lambda: self._engine_action("remove"))
        self.e_check.clicked.connect(self.check_updates)
        for b in (self.e_get, self.e_upd, self.e_back, self.e_rm, self.e_check):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        # 106.1 (the owner: "the Install updates drop-down is cut off"): on its own line under the buttons
        row = QHBoxLayout()
        row.addWidget(QLabel("Install updates"))
        self.policy = QComboBox()
        for key, label in engines.POLICIES.items():
            self.policy.addItem(label, key)
        self.policy.setCurrentIndex(max(0, self.policy.findData(getattr(self.s, "engine_updates", "notify"))))
        self.policy.setToolTip("How updates come")
        self.policy.currentIndexChanged.connect(lambda _i: setattr(self.s, "engine_updates",
                                                                   self.policy.currentData()))
        row.addWidget(self.policy)
        row.addStretch(1)
        lay.addLayout(row)

        # ---------------------------------------------------------------- disk use
        lay.addWidget(QLabel("<b>Disk use</b> – what each pack's own packages and each engine take",
                             wordWrap=True))
        self.disk = QTreeWidget()
        self.disk.setHeaderLabels(["What", "Kind", "Size"])
        self.disk.setRootIsDecorated(False)
        self.disk.setMinimumHeight(150)
        dh = self.disk.header()
        dh.setStretchLastSection(False)
        dh.setSectionResizeMode(0, QHeaderView.Stretch)
        lay.addWidget(self.disk)
        self._loaded = False
        self._engine_buttons()

    def showEvent(self, e):
        super().showEvent(e)
        if not self._loaded:
            self._loaded = True
            self.refresh_states()

    # ------------------------------------------------------------ ticks and presets
    def _set_ticks(self, ids):
        self.tree.blockSignals(True)
        for pid, it in self.items.items():
            it.setCheckState(0, Qt.Checked if pid in ids or packs.BY_ID[pid].core else Qt.Unchecked)
        self.tree.blockSignals(False)
        self.preset.setCurrentIndex(max(0, self.preset.findData(packs.preset_of(ids))))

    def ticked(self) -> list[str]:
        return [pid for pid, it in self.items.items() if it.checkState(0) == Qt.Checked]

    def _preset_picked(self, _i):
        key = self.preset.currentData()
        if key in packs.PRESETS:
            self._set_ticks(packs.PRESETS[key][1])
            self._store()

    def _ticked(self, _it, col):
        if col == 0:
            self.preset.setCurrentIndex(max(0, self.preset.findData(packs.preset_of(self.ticked()))))
            self._store()

    def _store(self):
        ids = packs.normalise(self.ticked())
        self.s.packs = [] if set(ids) == set(packs.ALL) else ids
        self.s.packs_asked = True
        self.packs_changed.emit()
        self._fill_engines()

    # ------------------------------------------------------------ states
    def refresh_states(self):
        """The packs' and engines' states, then the disk use (off the window thread: it looks at files). Phase 132: the
        states don't wait for the disk use any more – adding up tens of thousands of files takes long on a slow disk,
        and until then every state was empty."""
        def work():
            st = {pid: packs.missing(pid) for pid in packs.ALL}
            es = {eid: engines.status(eid, self._online or None) for eid in engines.ENGINES} \
                if self.engines_tree is not None else {}
            return st, es

        def done(r):
            if not _alive(self.tree):
                return
            st, es = r
            self._missing = st
            self._estates = es
            for pid, m in st.items():
                it = self.items[pid]
                if m.ready:
                    text = "Ready" + (f" (can add: {', '.join(engines.ENGINES[e].name for e in m.optional_engines)})"
                                      if m.optional_engines else "")
                    icon = "check-circle-outline"
                else:
                    need = [*m.modules, *(engines.ENGINES[e].name for e in m.engines)]
                    text = "Needs " + ", ".join(need)
                    icon = "alert-outline"
                it.setText(2, text)
                it.setToolTip(2, text)
                it.setIcon(2, theme.icon(icon))
            self._fill_engines()
            if self.disk is not None:
                if not self.disk.topLevelItemCount():          # (what will be listed, the sizes follow)
                    self._fill_disk(packs.disk_names())
                run_in_thread(lambda: packs.disk_use(self.s), lambda rows: _alive(self.disk) and self._fill_disk(rows),
                              failed)

        def failed(msg):
            if _alive(self.msg):
                self.msg.setText(f"Couldn't check: {msg}")

        run_in_thread(work, done, failed)

    def _fill_engines(self):
        if self.engines_tree is None or not hasattr(self, "_estates"):
            return
        users = packs.engine_users(self.s)
        sel = self._sel_engine()
        self.engines_tree.clear()
        for eid, es in self._estates.items():
            state = "Ready" if es.present else "Not installed"
            if es.can_update and es.present and es.newest:
                state = f"{es.newest} is available"
            if es.note:
                state += f" – {es.note}"
            it = QTreeWidgetItem(self.engines_tree, [es.name, es.version or "–", ", ".join(users.get(eid, [])) or
                                                     "no ticked pack", state])
            it.setData(0, Qt.UserRole, eid)
            it.setToolTip(0, es.what)
            it.setToolTip(3, state + (f"\nRoll back returns to {es.previous}" if es.can_roll_back else ""))
            it.setIcon(0, theme.icon("check-circle-outline" if es.present else "information-outline"))
            if eid == sel:
                it.setSelected(True)
        for i in range(2):
            self.engines_tree.resizeColumnToContents(i)
        self.engines_tree.setColumnWidth(2, min(260, max(120, self.engines_tree.sizeHintForColumn(2))))
        self._engine_buttons()

    def _fill_disk(self, rows):
        if self.disk is None:
            return
        from ..health import human
        self.disk.clear()
        total = 0
        known = all(size is not None for _w, _k, size in rows)
        for what, kind, size in rows:
            it = QTreeWidgetItem(self.disk, [what, "Pack" if kind == "pack" else "Engine",
                                             "…" if size is None else human(size)])
            it.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            total += size or 0
        t = QTreeWidgetItem(self.disk, ["Total", "", human(total) if known else "…"])
        f = t.font(0)
        f.setBold(True)
        for c in (0, 2):
            t.setFont(c, f)
        t.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
        self.disk.resizeColumnToContents(0)

    # ------------------------------------------------------------ getting what is missing
    def _set_busy(self, on: bool):
        self._busy = on
        self.get_b.setEnabled(not on)
        self.stop_b.setEnabled(on)
        self.prog.setVisible(on)
        if on:
            self.prog.setValue(0)
        if self.engines_tree is not None:
            self.e_check.setEnabled(not on)
            self._engine_buttons()

    def _stop_now(self):
        if self._stop is not None:
            self._stop.set()
            self.msg.setText("Stopping…")

    def plan(self) -> tuple[list[str], list[str]]:
        """What "Get" would install for the ticked packs: (pip packages, engines)."""
        ids = packs.normalise(self.ticked())
        reqs = packs.pip_for(ids, optional=False) if packs.can_pip() else []
        eng = []
        for pid in ids:
            for e in packs.missing(pid).engines:
                if engines.ENGINES[e].kind != "python" and e not in eng:
                    eng.append(e)
        return reqs, eng

    def get_missing(self):
        if self._busy:
            return
        reqs, eng = self.plan()
        if not reqs and not eng:
            if not packs.can_pip() and any(packs.missing(p).modules for p in self.ticked()):
                self.msg.setText(packs.FROZEN_NOTE)
            else:
                self.msg.setText("The ticked packs have everything they need.")
            return
        self._stop = stop = threading.Event()
        self._set_busy(True)
        line = self.line
        parts = len(eng) + (1 if reqs else 0)

        def work():
            done_msgs = []
            step = 0
            if reqs:
                line.text.emit("Installing " + ", ".join(reqs) + " …")
                ok, last = packs.install_python(reqs, on_line=lambda t: line.text.emit(t), stop=stop)
                if not ok:
                    raise RuntimeError(last)
                done_msgs.append("Packages installed.")
                step += 1
                line.frac.emit(step / parts)
            for e in eng:
                if stop.is_set():
                    raise InterruptedError("Stopped")
                line.text.emit(f"Getting {engines.ENGINES[e].name} …")
                done_msgs.append(run_engine_job(e, lambda f, s=step: line.frac.emit((s + f) / parts), stop))
                step += 1
            return " ".join(done_msgs)

        def done(text):
            if _alive(self.msg):
                self._set_busy(False)
                self.msg.setText(text + " Restart the app if a page says a part is still missing.")
                self.installed.emit()
                self.refresh_states()

        def fail(msg):
            if _alive(self.msg):
                self._set_busy(False)
                self.msg.setText("Stopped." if msg == "Stopped" else f"Couldn't finish: {msg}")
                self.refresh_states()
        run_in_thread(work, done, fail)

    # ------------------------------------------------------------ engines
    def _sel_engine(self) -> str:
        if self.engines_tree is None:
            return ""
        sel = self.engines_tree.selectedItems()
        it = sel[0] if sel else None
        return it.data(0, Qt.UserRole) if it is not None else ""

    def _engine_buttons(self):
        if self.engines_tree is None:
            return
        eid = self._sel_engine()
        es = getattr(self, "_estates", {}).get(eid)
        busy = self._busy
        info = engines.ENGINES.get(eid)
        self.e_get.setEnabled(bool(es) and not busy and not es.present and
                              (info.kind != "python" or (eid == "handwriting" and packs.can_pip())))
        self.e_upd.setEnabled(bool(es) and not busy and es.present and es.can_update and
                              (info.kind == "download" or eid in engines.PY_DIST))
        self.e_back.setEnabled(bool(es) and not busy and es.can_roll_back)
        used = packs.engine_users(self.s).get(eid, [])
        needed = any(eid in packs.BY_ID[p].engines for p in packs.chosen(self.s))
        self.e_rm.setEnabled(bool(es) and not busy and es.present and info.kind in ("download", "data")
                             and not needed)
        self.e_rm.setToolTip("Free its space" if not needed else
                             f"Needed by {', '.join(used)} – untick those packs first")

    def _engine_action(self, what: str):
        eid = self._sel_engine()
        if not eid or self._busy:
            return
        info = engines.ENGINES[eid]
        if what == "remove":
            if QMessageBox.question(self, "Remove", f"Remove {info.name} and free its space? It can be fetched "
                                                    "again later.") != QMessageBox.Yes:
                return
        self._stop = stop = threading.Event()
        self._set_busy(True)
        line = self.line
        self.msg.setText({"get": f"Getting {info.name} …", "update": f"Updating {info.name} …",
                          "back": f"Rolling back {info.name} …", "remove": f"Removing {info.name} …"}[what])

        def work():
            if what in ("get", "update"):
                if eid == "handwriting":
                    return engines.get_handwriting(on_line=lambda t: line.text.emit(t), stop=stop)
                if info.kind == "python":
                    ok, m = engines.py_update(eid)
                    if not ok:
                        raise RuntimeError(m)
                    return m
                return run_engine_job(eid, lambda f: line.frac.emit(f), stop)
            if what == "back":
                return engines.roll_back(eid)
            from ..health import human
            freed, problems = engines.remove(eid)
            return f"Freed {human(freed)}." + (f" Couldn't remove: {'; '.join(problems[:3])} (in use? – restart "
                                               "the app and try again)" if problems else "")

        def done(text):
            if _alive(self.msg):
                self._set_busy(False)
                engines.refresh()
                self.msg.setText(str(text))
                self.installed.emit()
                self.refresh_states()

        def fail(msg):
            if _alive(self.msg):
                self._set_busy(False)
                self.msg.setText("Stopped." if msg == "Stopped" else f"{info.name}: {msg}")
                self.refresh_states()
        run_in_thread(work, done, fail)

    def check_updates(self):
        if self._busy:
            return
        self.msg.setText("Looking for newer versions …")
        self.e_check.setEnabled(False)

        def done(found):
            if not _alive(self.msg):
                return
            self.e_check.setEnabled(True)
            self._online = found
            new = [f"{engines.ENGINES[e].name} {v}" for e, v in found.items()] + \
                [f"{engines.ENGINES[e].name} {engines.newest_build(e).version}" for e in engines.offline_updates()]
            self.msg.setText(("Newer: " + ", ".join(new) + " – select one and press Update.") if new
                             else "Everything is up to date.")
            self.refresh_states()

        def fail(msg):
            if _alive(self.msg):
                self.e_check.setEnabled(True)
                self.msg.setText(f"Couldn't check: {msg}")
        run_in_thread(engines.online_updates, done, fail)


def run_engine_job(eid: str, progress, stop) -> str:
    """Install an engine in the helper process (downloads and unpacking away from the window)."""
    from .. import pdf_jobs
    return str(pdf_jobs.run("engine_install", progress=progress, stop=stop, engine=eid))


class FeaturesDialog(QDialog):
    """The first-run question: which parts of the app you want (a preset or your own ticks)."""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose what you need")
        self.setWindowIcon(theme.icon("puzzle-outline"))
        self.resize(860, 520)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>Welcome!</b> Which parts of the app do you want? Pick a starting point or tick your "
                             "own. You can change this any time in Settings → Features & engines.", wordWrap=True))
        # Phase 77: what this PC has, and the starting point that suits it (preselected until you change it)
        self.pc_msg = QLabel("Your PC: checking…", wordWrap=True)
        self.pc_msg.setTextFormat(Qt.RichText)
        lay.addWidget(self.pc_msg)
        self.page = FeaturesPage(settings, self, first_run=True)
        lay.addWidget(self.page, 1)
        self._touched = False
        self.page.packs_changed.connect(lambda: setattr(self, "_touched", True))   # (only the user's ticks / preset)
        self.suggested = ""
        bb = QDialogButtonBox()
        self.ok = bb.addButton("Start", QDialogButtonBox.AcceptRole)
        bb.accepted.connect(self._accept)
        lay.addWidget(bb)

        self._check_pc()

    def _check_pc(self):
        from .. import hardware
        scr = self.screen().availableGeometry() if self.screen() else None
        size = (scr.width(), scr.height()) if scr else (0, 0)
        folder = getattr(self.page.s, "download_dir", "") or ""
        run_in_thread(lambda: hardware.detect(folder, screen=size), self._pc_known, lambda _m: self.pc_msg.hide())

    def _pc_known(self, pc):
        from .. import hardware
        try:
            self.pc_msg.objectName()
        except RuntimeError:                       # (closed already)
            return
        tips, preset = hardware.advice(pc)
        mark = {"note": "•", "warn": "⚠"}
        lines = [f"<b>Your PC:</b> {hardware.summary(pc) or 'not known'}"]
        lines += [f"{mark[lv]} {t}" for lv, t in tips if lv in mark]
        if preset != "everything":
            lines.append(f"Suggested starting point: <b>{packs.PRESETS[preset][0]}</b> (you can still tick more).")
        self.pc_msg.setText("<br>".join(lines))
        self.suggested = preset
        if preset in packs.PRESETS and not self._touched:
            self.page._set_ticks(packs.PRESETS[preset][1])   # (doesn't store – Start does)

    def _accept(self):
        self.page._store()
        self.accept()
