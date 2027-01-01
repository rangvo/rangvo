"""Settings dialog."""
from __future__ import annotations

import copy
import functools

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGroupBox,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QTimeEdit,
                               QToolButton, QVBoxLayout, QWidget)
from shiboken6 import isValid

from .. import system
from ..config import Settings
from ..engine.media_engine import FORMAT_PRESETS, update_ytdlp, ytdlp_version
from ..tools import app_root, ffmpeg_exe, sevenzip_exe
from . import theme
from .bridge import run_in_thread

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _tip_html(t: str) -> str:
    """One tip as a paragraph – a short name before " – " in bold (Phase 88: the tooltips' explanations)."""
    import html
    head, sep, rest = t.partition(" – ")
    if sep and len(head) <= 40 and "." not in head:
        return f"<p><b>{html.escape(head)}</b> – {html.escape(rest)}</p>"
    return f"<p>{html.escape(t)}</p>"


class SectionList(QWidget):
    """Settings sections as a list on the left (readable with many sections), page on the right."""

    ICONS = {"General": "tune", "Connection": "lan", "Video sites": "youtube", "Torrents": "magnet",
             "After download": "package-variant", "Rules": "folder-swap-outline", "Scheduler": "calendar-clock", "Browser": "google-chrome",
             "Remote": "cellphone-link", "Library": "bookshelf", "Player": "play-circle-outline",
             "Help & tips": "help-circle-outline", "Features & engines": "puzzle-outline",
             "Updates & health": "heart-pulse"}

    def __init__(self):
        super().__init__()
        from PySide6.QtWidgets import QListWidget, QStackedWidget
        self.list = QListWidget(objectName="nav")
        self.list.setFixedWidth(214)                # (106.1: "Features & engines" whole at 125 % too)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)     # (Phase 95: no stray scroll bar)
        self.stack = QStackedWidget()
        self._later: dict[int, object] = {}         # Phase 140: row → what makes that section, until it is first shown
        self.list.currentRowChanged.connect(self._show_row)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.list)
        lay.addWidget(self.stack, 1)

    def _show_row(self, i: int) -> None:
        self.make(i)
        self.stack.setCurrentIndex(i)

    def make(self, i: int) -> None:
        """Phase 140 (freezes.log: Settings held the window for 1.1–1.4 s, all 14 sections were made to show one)."""
        fn = self._later.pop(i, None)
        if fn is None:
            return
        with theme.building():
            w = fn()
            theme.style_lists(w)
        self._fill(self.stack.widget(i), w)

    def add_later(self, make, name) -> None:
        from PySide6.QtWidgets import QFrame, QListWidgetItem, QScrollArea
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        self._later[self.stack.count()] = make
        self.stack.addWidget(area)
        self.list.addItem(QListWidgetItem(theme.icon(self.ICONS.get(name, "cog-outline")), name))

    def addTab(self, w, name):
        self.add_later(lambda: w, name)
        self.make(self.count() - 1)
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(0)

    def _fill(self, area, w) -> None:
        # Phase 95 (the owner: "the options are not readable"): the page was wider than the window and its right
        # side was simply cut off (no scroll bar) – long lines now wrap, and anything still too wide can be scrolled
        # to instead of being hidden
        from PySide6.QtWidgets import QLabel as _L
        for lab in w.findChildren(_L):
            if not lab.wordWrap() and len(lab.text()) > 60 and lab.pixmap().isNull():
                lab.setWordWrap(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # (and the rows sit together at the top – a short page no longer spreads its rows down the whole window)
        from PySide6.QtWidgets import QVBoxLayout as _V
        holder = QWidget()
        hl = _V(holder)
        hl.setContentsMargins(0, 0, 0, 0)
        area.setWidget(holder)                           # (Phase 140: first the frame, then what is in it – styled once)
        with theme.building():                           # (500 events; each waited its turn while another section still
            w.hide()                                     #  added up the disk use in a thread: 0.2 s)
            hl.addWidget(w)
        hl.addStretch(1)
        w.show()

    def count(self):
        return self.list.count()

    def tabText(self, i):
        return self.list.item(i).text()

    def setCurrentIndex(self, i):
        self.list.setCurrentRow(i)


@functools.cache
def _fields_of(method: str) -> frozenset:
    """The names a section's method gives to its fields (every `self.name = …` in it)."""
    import dis
    code = getattr(SettingsDialog, method).__code__
    return frozenset(i.argval for i in dis.get_instructions(code) if i.opname == "STORE_ATTR")


class SettingsDialog(QDialog):
    # the sections, and what makes each (Phase 140: when it is first shown – or when one of its fields is asked for)
    SECTIONS = (("General", "_general"), ("Connection", "_connection"), ("Video sites", "_media"),
                ("Torrents", "_torrents"), ("After download", "_after"), ("Rules", "_rules"), ("Scheduler", "_scheduler"),
                ("Browser", "_browser"), ("Remote", "_remote"), ("Library", "_library"), ("Player", "_player"),
                ("Help & tips", "_player_keys"),           # (Phase 63: was "Player keys"; 88: "Help & tips")
                ("Features & engines", "_features"), ("Updates & health", "_health"))

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setWindowIcon(theme.icon("cog-outline"))
        self.resize(990, 640)
        self.s = copy.deepcopy(settings)
        tabs = SectionList()
        self.sections = tabs
        self._parent_conv = getattr(parent, "conv", None)
        for name, how in self.SECTIONS:
            tabs.add_later(getattr(self, how), name)
        tabs.setCurrentIndex(0)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        save = bb.button(QDialogButtonBox.Save)          # (106.1: Save is the window's one main button)
        save.setObjectName("primary")
        save.setDefault(True)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(bb)

    # ---------------------------------------------------------------- tabs
    def made(self, name: str) -> bool:
        """Whether a section was opened (or asked for) in this window – only then can anything in it have changed."""
        return [n for n, _h in self.SECTIONS].index(name) not in self.sections._later

    def __getattr__(self, name: str):
        """A field of a section that isn't made yet: the section is made now (`dialog.proxy` → Connection)."""
        if not name.startswith("_") and "sections" in self.__dict__:
            for i, (_n, how) in enumerate(self.SECTIONS):
                if i in self.sections._later and name in _fields_of(how):
                    self.sections.make(i)
                    return getattr(self, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def _rules(self):
        from .rules_editor import RulesEditor
        self.rules = RulesEditor(self.s)
        return self.rules

    def _features(self):
        from .features_page import FeaturesPage              # Phase 74: packs, shared engines, disk use
        self.features = FeaturesPage(self.s)
        return self.features

    def _health(self):
        from .health_page import HealthPage                  # Phase 45
        self.health = HealthPage(self.s, self._parent_conv)
        return self.health

    def _general(self):
        w = QWidget()
        f = QFormLayout(w)
        self.dl_dir = QLineEdit(self.s.download_dir)
        b = QToolButton(icon=theme.icon("folder-outline"))
        b.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        b.clicked.connect(lambda: self._pick(self.dl_dir))
        row = QHBoxLayout()
        row.addWidget(self.dl_dir)
        row.addWidget(b)
        f.addRow("Download folder", row)
        self.cats = QCheckBox("Sort into sub-folders (Video, Music, Documents…)")
        self.cats.setChecked(self.s.use_categories)
        f.addRow("", self.cats)
        self.parallel = QSpinBox(minimum=1, maximum=20, value=self.s.max_parallel)
        f.addRow("Downloads at the same time", self.parallel)
        from ..article import FORMATS
        self.art_fmt = QComboBox()
        for key, (label, _e) in FORMATS.items():
            self.art_fmt.addItem(label, key)
        self.art_fmt.setCurrentIndex(max(0, self.art_fmt.findData(self.s.article_format)))
        f.addRow("Saved news articles", self.art_fmt)
        self.conns = QSpinBox(minimum=1, maximum=32, value=self.s.connections)
        f.addRow("Connections per download", self.conns)
        self.limit = QSpinBox(minimum=0, maximum=10_000_000, value=self.s.speed_limit_kbps, suffix=" KB/s",
                              specialValueText="No limit", singleStep=100)
        f.addRow("Global speed limit", self.limit)
        self.clip = QCheckBox("Watch clipboard for links")
        self.clip.setChecked(self.s.clipboard_monitor)
        self.clip_target = QComboBox()
        # (7 Dec 2026, the owner: no other programs' names here – say what each choice does)
        self.clip_target.addItem("Collect them quietly in the Link Grabber", "grabber")
        self.clip_target.addItem("Ask each time (open Add download)", "dialog")
        self.clip_target.setCurrentIndex(max(0, self.clip_target.findData(self.s.clipboard_target)))
        self.tray = QCheckBox("Close button minimises to the system tray")
        self.tray.setChecked(self.s.minimize_to_tray)
        self.notify = QCheckBox("Show a notification when a download finishes")
        self.notify.setChecked(self.s.notify_on_complete)
        self.startmin = QCheckBox("Start minimised in the tray")
        self.startmin.setChecked(self.s.start_minimized)
        self.autostart = QCheckBox("Start with Windows (in the tray)")
        self.autostart.setChecked(self.s.start_with_windows)
        self.autostart.setEnabled(system.IS_WIN)
        self.skin = QComboBox()
        for name in theme.SKINS:
            self.skin.addItem(theme.skin_swatch(name), name, name)     # (Phase 142: the skin itself, small)
        self.skin.setCurrentIndex(max(0, self.skin.findData(self.s.skin)))
        f.addRow("Skin (colours)", self.skin)
        self.your_name = QLineEdit(getattr(self.s, "display_name", ""), placeholderText="optional – e.g. Tanmoy")
        self.your_name.setMaxLength(40)
        self.your_name.setToolTip("Your name")
        f.addRow("Your name", self.your_name)
        f.addRow("", self.clip)
        f.addRow("Copied links go to", self.clip_target)
        self.go_there = QCheckBox("Open the Downloads page after adding links (off: stay on the page you are on)")
        self.go_there.setChecked(bool(getattr(self.s, "downloads_after_add", False)))
        f.addRow("", self.go_there)
        self.screen_key = QCheckBox("Ctrl+Alt+T anywhere in Windows: copy text from the screen (drag a box around it)")
        self.screen_key.setChecked(getattr(self.s, "screen_text_hotkey", True))     # (Phase 75)
        self.screen_key.setEnabled(system.IS_WIN)
        for c in (self.tray, self.notify, self.startmin, self.autostart, self.screen_key):
            f.addRow("", c)
        self.remember = QCheckBox("Remember the window, its last page and pages opened on their own")
        self.remember.setChecked(self.s.remember_layout)
        f.addRow("Window layout", self.remember)
        reset = QPushButton(theme.icon("restore"), "Reset the window layout now")
        reset.setToolTip("Reset the window layout")
        done = QLabel("", objectName="hint")

        def do_reset():
            lm = getattr(self.parent(), "layouts", None)
            if lm is not None:
                lm.reset()
                done.setText("Done.")
        reset.clicked.connect(do_reset)
        row = QHBoxLayout()
        row.addWidget(reset)
        row.addWidget(done, 1)
        f.addRow("", row)
        return w

    def _connection(self):
        w = QWidget()
        f = QFormLayout(w)
        self.timeout = QSpinBox(minimum=5, maximum=300, value=self.s.timeout, suffix=" s")
        self.retries = QSpinBox(minimum=0, maximum=100, value=self.s.max_retries)
        self.ua = QLineEdit(self.s.user_agent)
        self.proxy = QLineEdit(self.s.proxy, placeholderText="http://host:port  or  socks5://host:port")
        self.ssl = QCheckBox("Verify SSL certificates (recommended)")
        self.ssl.setChecked(self.s.verify_ssl)
        f.addRow("Timeout", self.timeout)
        f.addRow("Retries", self.retries)
        f.addRow("User-Agent", self.ua)
        f.addRow("Proxy", self.proxy)
        f.addRow("", self.ssl)
        self.motw = QCheckBox("Mark downloaded files as coming from the internet (recommended)")
        self.motw.setToolTip("Mark downloaded files")
        self.motw.setChecked(self.s.mark_of_web)
        f.addRow("", self.motw)
        self.scan_progs = QCheckBox("Scan downloaded programs with Windows Defender (recommended)")
        self.scan_progs.setToolTip("Scan programs with Defender")
        self.scan_progs.setChecked(getattr(self.s, "finder_scan_programs", True))
        f.addRow("", self.scan_progs)
        self.content_chk = QCheckBox("Check that downloaded files are what they claim to be (recommended)")
        self.content_chk.setToolTip("Check downloaded files")
        self.content_chk.setChecked(getattr(self.s, "check_download_content", True))
        f.addRow("", self.content_chk)
        return w

    def _media(self):
        w = QWidget()
        f = QFormLayout(w)
        self.fmt = QComboBox()
        for k, (label, _a, _h) in FORMAT_PRESETS.items():
            self.fmt.addItem(label, k)
        self.fmt.setCurrentIndex(max(0, self.fmt.findData(self.s.media_format)))
        f.addRow("Default quality", self.fmt)
        self.subs = QCheckBox("Download and embed English subtitles")
        self.subs.setChecked(self.s.media_subtitles)
        f.addRow("", self.subs)
        self.cookies = QComboBox()
        for label, v in (("Don't use", ""), ("Chrome", "chrome"), ("Edge", "edge"), ("Firefox", "firefox"),
                         ("Brave", "brave"), ("Opera", "opera")):
            self.cookies.addItem(label, v)
        self.cookies.setCurrentIndex(max(0, self.cookies.findData(self.s.cookies_from_browser)))
        f.addRow("Use cookies from browser", self.cookies)
        f.addRow("", QLabel("Needed for private, age-restricted or members-only videos. Chrome/Edge may need "
                            "to be closed while downloading because they lock their cookie database.",
                            objectName="hint", wordWrap=True))
        self.ytv = QLabel(f"yt-dlp version: {ytdlp_version()}")
        self.ytv.setWordWrap(True)                 # (Phase 95: the whole result is read)
        upd = QPushButton(theme.icon("update"), "Update yt-dlp")
        upd.clicked.connect(self._update_ytdlp)
        self.upd_b = upd
        row = QHBoxLayout()
        row.addWidget(self.ytv)
        row.addStretch()
        row.addWidget(upd)
        f.addRow(row)
        f.addRow("", QLabel("If a site stops working, update yt-dlp first – sites change often.",
                            objectName="hint", wordWrap=True))
        return w

    def _torrents(self):
        from ..engine import torrent_engine
        from PySide6.QtWidgets import QDoubleSpinBox
        w = QWidget()
        f = QFormLayout(w)
        # 106.1 (the owner: "one home for all engines"): gallery-dl's version and update are in Features & engines
        # only – this page is the torrent settings
        engine = QLabel(objectName="hint")

        def say(state: str) -> None:
            if isValid(engine):
                engine.setText(f"Torrent engine (libtorrent): {state}<br>Other engines (yt-dlp, gallery-dl …): Settings → "
                               "Features & engines.")
        say("checking…")                             # (Phase 140b: loading it to look held the window 350–400 ms on his PC)
        run_in_thread(torrent_engine.available, lambda ok: say("ready ✔" if ok else
                                                               "missing – run setup.bat (needs Python 3.11–3.13)"))
        f.addRow(engine)
        self.tchoose = QCheckBox("Ask which files to download when a torrent has several")     # Phase 51
        self.tchoose.setChecked(bool(getattr(self.s, "torrent_choose_files", True)))
        self.tchoose.setToolTip("Choose files of a torrent")
        f.addRow("", self.tchoose)
        self.seed = QDoubleSpinBox(minimum=0, maximum=20, value=float(self.s.torrent_seed_ratio), decimals=1,
                                   singleStep=0.5, specialValueText="Stop when downloaded")
        f.addRow("Keep seeding until ratio", self.seed)
        f.addRow("", QLabel("Seeding = sharing the file back with others after you have it. "
                            "It stops when the ratio is reached or the app closes.", objectName="hint",
                            wordWrap=True))
        self.up_limit = QSpinBox(minimum=0, maximum=10_000_000, value=self.s.torrent_upload_limit_kbps,
                                 suffix=" KB/s", specialValueText="No limit", singleStep=50)
        f.addRow("Upload limit", self.up_limit)
        self.tport = QSpinBox(minimum=0, maximum=65535, value=self.s.torrent_port, specialValueText="Random")
        f.addRow("Listening port", self.tport)
        assoc = QPushButton(theme.icon("magnet"), "Open magnet links and .torrent files with this app")
        assoc.setEnabled(system.IS_WIN)
        assoc.clicked.connect(self._associate)
        f.addRow(assoc)
        f.addRow("", QLabel("Only download torrents you have the right to share (Linux ISOs, open "
                            "datasets, public-domain media, your own files…).", objectName="hint", wordWrap=True))
        return w

    def _associate(self):
        ok, msg = system.associate_torrents()
        (QMessageBox.information if ok else QMessageBox.warning)(self, "Torrents", msg)

    def _after(self):
        w = QWidget()
        f = QFormLayout(w)
        self.extract = QCheckBox("Extract archives automatically (zip, 7z, rar, tar)")
        self.extract.setChecked(self.s.auto_extract)
        self.delarc = QCheckBox("Delete the archive after successful extraction")
        self.delarc.setChecked(self.s.delete_archive_after_extract)
        self.pwds = QPlainTextEdit("\n".join(self.s.archive_passwords))
        self.pwds.setPlaceholderText("One password per line – tried automatically")
        self.pwds.setFixedHeight(80)
        # Phase 102: where finished files open, what PDFs open in, tidy names
        self.open_in = QComboBox()
        self.open_in.addItem("In Rangvo – Player, Reader, PDF Tools, Images", "rangvo")
        self.open_in.addItem("In Windows' usual program", "windows")
        self.open_in.setCurrentIndex(max(0, self.open_in.findData(getattr(self.s, "open_finished_in", "rangvo"))))
        self.pdf_as = QComboBox()
        self.pdf_as.addItem("Ask the first time", "")
        self.pdf_as.addItem("Read them (Library & Reader)", "read")
        self.pdf_as.addItem("Edit them (PDF Tools)", "edit")
        self.pdf_as.setCurrentIndex(max(0, self.pdf_as.findData(getattr(self.s, "pdf_open_as", "") or "")))
        self.tidy = QCheckBox("Tidy video names (no “36K views · 12K reactions”, page names or rows of hashtags)")
        self.tidy.setChecked(bool(getattr(self.s, "tidy_names", True)))
        f.addRow("Open finished files", self.open_in)
        f.addRow("PDFs from outside", self.pdf_as)
        f.addRow("", self.tidy)
        f.addRow("", self.extract)
        f.addRow("", self.delarc)
        f.addRow("Archive passwords", self.pwds)
        f.addRow("", QLabel(f"7-Zip / WinRAR (for RAR): {'found ✔' if sevenzip_exe() else 'not found – install 7-Zip or WinRAR for RAR support'}",
                            objectName="hint"))
        self.conv_dir = QLineEdit(self.s.converter_output_dir, placeholderText="Same folder as the source")
        b = QToolButton(icon=theme.icon("folder-outline"))
        b.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        b.clicked.connect(lambda: self._pick(self.conv_dir))
        row = QHBoxLayout()
        row.addWidget(self.conv_dir)
        row.addWidget(b)
        f.addRow("Converter output", row)
        self.gpu = QCheckBox("Use the graphics card for converting, exporting and recording")
        self.gpu.setChecked(self.s.use_gpu)
        f.addRow("", self.gpu)
        # Phase 95 (the owner: "ticked here, but About says not available – please be transparent"): what this PC
        # really has, found in the background; with nothing to use the tick can't be set
        self.gpu_state = QLabel("Checking the graphics card…", objectName="hint", wordWrap=True)
        f.addRow("", self.gpu_state)
        self._gpu_none = False

        def found(rep):
            from ..converter import gpu_summary
            try:
                self.gpu_state.setText(gpu_summary(rep["encoders"], rep["reason"]))
                if not rep["encoders"]:
                    self._gpu_none = True
                    self.gpu.setChecked(False)
                    self.gpu.setEnabled(False)
            except RuntimeError:                                  # (Settings closed meanwhile)
                pass
        from ..converter import gpu_report
        from .bridge import run_in_thread
        run_in_thread(gpu_report, found, lambda _e: None)
        f.addRow("", QLabel(f"FFmpeg: {ffmpeg_exe() or 'NOT FOUND'}", objectName="hint", wordWrap=True))
        return w

    def _scheduler(self):
        w = QWidget()
        f = QFormLayout(w)
        sch = self.s.scheduler
        self.sch_on = QCheckBox("Enable scheduler (queue waits for the start time)")
        self.sch_on.setChecked(sch.enabled)
        f.addRow("", self.sch_on)
        self.sch_start = QTimeEdit(QTime.fromString(sch.start_time or "02:00", "HH:mm"))
        self.sch_start.setDisplayFormat("HH:mm")
        f.addRow("Start queue at", self.sch_start)
        self.sch_stop_on = QCheckBox("Stop at")
        self.sch_stop_on.setChecked(bool(sch.stop_time))
        self.sch_stop = QTimeEdit(QTime.fromString(sch.stop_time or "07:00", "HH:mm"))
        self.sch_stop.setDisplayFormat("HH:mm")
        f.addRow(self.sch_stop_on, self.sch_stop)
        days = QHBoxLayout()
        self.day_boxes = []
        for i, d in enumerate(DAYS):
            c = QCheckBox(d)
            c.setChecked(i in sch.days)
            self.day_boxes.append(c)
            days.addWidget(c)
        f.addRow("Days", days)
        self.after = QComboBox()
        for label, v in (("Do nothing", "none"), ("Exit the app", "exit"), ("Sleep the PC", "sleep"),
                         ("Shut down the PC", "shutdown")):
            self.after.addItem(label, v)
        self.after.setCurrentIndex(max(0, self.after.findData(sch.after_queue_done)))
        f.addRow("When the queue is done", self.after)
        f.addRow("", QLabel("Shut down waits 60 s; run 'shutdown /a' to cancel.", objectName="hint"))
        f.addRow(QLabel("<b>Speed limit by time of day</b> (first matching rule wins; outside the rules the "
                        "normal limit applies)"))
        self.rules_box = QVBoxLayout()
        self.rule_rows = []
        for r in self.s.speed_rules or []:
            self._add_rule(r)
        addr = QPushButton(theme.icon("plus"), "Add rule")
        addr.clicked.connect(lambda: self._add_rule({"start": "09:00", "end": "18:00", "kbps": 512,
                                                      "days": [0, 1, 2, 3, 4]}))
        f.addRow(self.rules_box)
        f.addRow(addr)
        f.addRow(QLabel("<b>While the PC is busy</b> (games, films, other programs)"))
        self.busy_on = QCheckBox("Hold downloads back while…")
        self.busy_on.setChecked(self.s.busy_enabled)
        f.addRow("", self.busy_on)
        self.busy_fs = QCheckBox("a full-screen program runs (game, film, presentation – not this app's Player)")
        self.busy_fs.setChecked(self.s.busy_fullscreen)
        f.addRow("", self.busy_fs)
        self.busy_progs = QLineEdit(", ".join(self.s.busy_programs),
                                    placeholderText="or one of these programs runs, e.g. valorant.exe, obs64.exe")
        f.addRow("Programs", self.busy_progs)
        self.busy_act = QComboBox()
        self.busy_act.addItem("Pause the downloads (they continue afterwards)", "pause")
        self.busy_act.addItem("Slow them down to…", "slow")
        self.busy_act.setCurrentIndex(max(0, self.busy_act.findData(self.s.busy_action)))
        self.busy_kb = QSpinBox(minimum=1, maximum=1_000_000, value=max(1, self.s.busy_kbps), suffix=" KB/s",
                                singleStep=50)
        row = QHBoxLayout()
        row.addWidget(self.busy_act, 1)
        row.addWidget(self.busy_kb)
        f.addRow("Then", row)
        self.busy_kb.setEnabled(self.s.busy_action == "slow")
        self.busy_act.currentIndexChanged.connect(lambda: self.busy_kb.setEnabled(self.busy_act.currentData() == "slow"))
        return w

    def _add_rule(self, r: dict):
        row = QHBoxLayout()
        st = QTimeEdit(QTime.fromString(r.get("start", "09:00"), "HH:mm"))
        en = QTimeEdit(QTime.fromString(r.get("end", "18:00"), "HH:mm"))
        for t in (st, en):
            t.setDisplayFormat("HH:mm")
        kb = QSpinBox(minimum=0, maximum=10_000_000, value=int(r.get("kbps", 512)), suffix=" KB/s",
                      specialValueText="No limit", singleStep=128)
        days = QComboBox()
        for label, v in (("Every day", [0, 1, 2, 3, 4, 5, 6]), ("Mon–Fri", [0, 1, 2, 3, 4]), ("Sat–Sun", [5, 6])):
            days.addItem(label, v)
        cur = r.get("days", [0, 1, 2, 3, 4, 5, 6])
        for i in range(days.count()):
            if days.itemData(i) == cur:
                days.setCurrentIndex(i)
        rm = QToolButton(icon=theme.icon("close"))
        rm.setToolTip("Remove this rule")            # (Phase 63: no button without a word)
        holder = QWidget()
        holder.setLayout(row)
        for wdg in (QLabel("From"), st, QLabel("to"), en, kb, days, rm):
            row.addWidget(wdg)
        entry = (holder, st, en, kb, days)
        self.rule_rows.append(entry)
        rm.clicked.connect(lambda: (self.rule_rows.remove(entry), holder.deleteLater()))
        self.rules_box.addWidget(holder)

    def _remote(self):
        from ..remote import lan_ip, new_pin, qr_png
        from PySide6.QtGui import QPixmap
        w = QWidget()
        f = QFormLayout(w)
        from .remote_check import RemoteCheck                 # Phase 95: why the phone can't reach it – and the fix
        self.r_check = RemoteCheck(self.s, self.parent() if hasattr(self.parent(), "apply_remote") else None)
        f.addRow(self.r_check)                                 # (runs when the Remote section is seen)
        self.r_on = QCheckBox("Allow control from my phone/tablet on the same Wi-Fi")
        self.r_on.setChecked(self.s.remote_enabled)
        self.r_port = QSpinBox(minimum=1024, maximum=65000, value=self.s.remote_port)
        if not self.s.remote_pin:
            self.s.remote_pin = new_pin()
        self.r_pin = QLineEdit(self.s.remote_pin)
        self.r_pin.setReadOnly(True)
        newp = QPushButton(theme.icon("refresh"), "New PIN")
        pr = QHBoxLayout()
        pr.addWidget(self.r_pin)
        pr.addWidget(newp)
        self.r_addr = QLabel("", objectName="hint")
        self.r_addr.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.r_qr = QLabel()

        self.r_qr.setFixedHeight(180)

        def update_qr():
            port = self.r_port.value()

            def draw():
                url = f"http://{lan_ip()}:{port}/"
                return url, qr_png(url)           # (Phase 92: the address only – the PC is asked to allow the phone)

            def show(got):                        # (Phase 140b: drawn away from the window – 330–400 ms on his PC)
                if not isValid(w) or port != self.r_port.value():
                    return
                self.r_addr.setText(f"On your phone open <b>{got[0]}</b> – or scan:" + note[0])
                pm = QPixmap()
                pm.loadFromData(got[1])
                self.r_qr.setPixmap(pm.scaled(180, 180, Qt.KeepAspectRatio))
            run_in_thread(draw, show, lambda _m: None)
        note = [""]

        def regen():
            self.r_pin.setText(new_pin())
            note[0] = "<br><b>The new PIN works after you press Save.</b>"
            update_qr()
        newp.clicked.connect(regen)
        self.r_port.valueChanged.connect(update_qr)
        update_qr()
        self.r_check.address_found = update_qr          # (Phase 95: the QR shows the Wi-Fi address the check found)
        from PySide6.QtCore import QTimer
        self._qr_timer = QTimer(w, interval=60_000)          # (2.42.3: the one-time code stays fresh while open)
        self._qr_timer.timeout.connect(lambda: self.r_pin.text() == self.s.remote_pin and update_qr())
        self._qr_timer.start()
        f.addRow("", self.r_on)
        f.addRow("Port", self.r_port)
        f.addRow("PIN", pr)
        f.addRow(self.r_addr)
        f.addRow(self.r_qr)
        f.addRow(QLabel("On the phone tap “Ask the PC to allow this phone”: this PC shows the same code and asks – "
                        "only your “Allow” lets it in. Or type the PIN. The QR code holds just the address – no PIN, "
                        "no code.", objectName="hint", wordWrap=True))
        f.addRow(QLabel("Works on your home network only (Check the remote above says what is missing). To reach "
                        "your PC from outside home, install the free <b>Tailscale</b> app on both devices instead "
                        "of opening router ports.", objectName="hint", wordWrap=True))
        self.lan_public = QCheckBox("Also on networks Windows calls “Public” (not recommended)")
        self.lan_public.setToolTip("Public networks too")
        self.lan_public.setChecked(self.s.lan_allow_public)
        f.addRow("", self.lan_public)
        f.addRow(QLabel("<b>Media server for TVs (DLNA)</b>"))
        self.dlna_on = QCheckBox("Show my downloads to smart TVs and media apps on the home network")
        self.dlna_on.setToolTip("Media server")
        self.dlna_on.setChecked(self.s.dlna_server)
        f.addRow("", self.dlna_on)
        self.dlna_dir = QLineEdit(self.s.dlna_folder, placeholderText="The download folder")
        b = QToolButton(icon=theme.icon("folder-outline"))
        b.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        b.clicked.connect(lambda: self._pick(self.dlna_dir))
        row = QHBoxLayout()
        row.addWidget(self.dlna_dir)
        row.addWidget(b)
        f.addRow("Folder", row)
        self.dlna_port = QSpinBox(minimum=1024, maximum=65000, value=self.s.dlna_port)
        f.addRow("Port", self.dlna_port)
        f.addRow("", QLabel("On the TV look for “Rangvo” under Sources / Media / DLNA. Casting from "
                            "the Player (Cast to TV) also finds DLNA TVs, without this.", objectName="hint",
                            wordWrap=True))
        return w

    def _library(self):
        w = QWidget()
        f = QFormLayout(w)
        self.lib_add = QCheckBox("Add finished eBook and PDF downloads to the Library automatically")
        self.lib_add.setChecked(self.s.add_downloads_to_library)
        # Phase 107: short PDFs (a judgment, a form, a receipt) and printed web pages aren't books
        self.lib_small = QCheckBox("Not PDFs under 20 pages or web pages saved as PDF")
        self.lib_small.setChecked(getattr(self.s, "library_skip_small", True))
        self.lib_small.setEnabled(self.lib_add.isChecked())
        self.lib_add.toggled.connect(self.lib_small.setEnabled)
        self.sync_dir = QLineEdit(self.s.library_sync_folder, placeholderText="e.g. C:\\Users\\you\\OneDrive\\Books-sync")
        b = QToolButton(icon=theme.icon("folder-outline"))
        b.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        b.clicked.connect(lambda: self._pick(self.sync_dir))
        row = QHBoxLayout()
        row.addWidget(self.sync_dir)
        row.addWidget(b)
        self.dav_url = QLineEdit(self.s.webdav_url, placeholderText="https://cloud.example.com/remote.php/dav/files/you/")
        self.dav_user = QLineEdit(self.s.webdav_user)
        self.dav_pass = QLineEdit(self.s.webdav_password)
        self.dav_pass.setEchoMode(QLineEdit.Password)
        f.addRow("", self.lib_add)
        small_row = QHBoxLayout()
        small_row.setContentsMargins(24, 0, 0, 0)                 # (under the box above: it belongs to it)
        small_row.addWidget(self.lib_small)
        f.addRow("", small_row)
        self.goal = QSpinBox(minimum=0, maximum=600, singleStep=5, suffix=" min a day",
                             value=getattr(self.s, "reading_goal_min", 0))
        self.goal.setSpecialValueText("no goal")
        self.goal.setToolTip("Daily reading goal")
        f.addRow("Daily reading goal", self.goal)
        self.page_effect = QComboBox()                        # Phase 49
        for label, v in (("Page curl – turn pages like paper", "curl"), ("Slide", "slide"), ("Instant", "none")):
            self.page_effect.addItem(label, v)
        eff = getattr(self.s, "reader_page_effect", "curl") if getattr(self.s, "reader_page_turn", True) else "none"
        self.page_effect.setCurrentIndex(max(0, self.page_effect.findData(eff)))
        f.addRow("Reader page turn", self.page_effect)
        from .book_view import PAPERS                            # Phase 50
        self.paper_kind = QComboBox()
        for k, v in PAPERS.items():
            self.paper_kind.addItem(v["name"], k)
        self.paper_kind.setCurrentIndex(max(0, self.paper_kind.findData(getattr(self.s, "reader_paper", "offset"))))
        self.paper_kind.setToolTip("Paper look")
        f.addRow("Paper", self.paper_kind)
        self.book_depth = QCheckBox("Show how far you are in the book (the blocks of pages, the bow of the pages)")
        self.book_depth.setChecked(bool(getattr(self.s, "reader_book_depth", True)))
        f.addRow("", self.book_depth)
        f.addRow(QLabel("<b>Online parts of the Library</b> (nothing about you is sent)"))
        self.lib_pop = QCheckBox("Popular Now – Open Library (trending, your shelves' subjects), Project Gutenberg")
        self.lib_news = QCheckBox("Book World news – The Guardian, Literary Hub, Open Culture, NPR (books)")
        self.lib_stories = QCheckBox("Behind your books – Wikipedia (searches the titles of books you're reading)")
        self.lib_gnews = QCheckBox("Behind your books – also Google News (sends those titles and authors to Google)")
        self.lib_details = QCheckBox("Fill in book details (Open Library, Wikipedia – sends the title and author)")
        for cb, attr in ((self.lib_pop, "library_popular"), (self.lib_news, "library_news"),
                         (self.lib_stories, "library_stories"), (self.lib_gnews, "library_google_news"),
                         (self.lib_details, "library_details_online")):
            cb.setChecked(bool(getattr(self.s, attr, True)))
            f.addRow("", cb)
        self.gb_key = QLineEdit(getattr(self.s, "google_books_key", ""), placeholderText="optional")
        self.gb_key.setEchoMode(QLineEdit.Password)
        self.gb_key.setToolTip("Google Books key")
        f.addRow("Google Books key", self.gb_key)
        f.addRow(QLabel("<b>Sync reading positions, bookmarks, tags and favourites between PCs</b>"))
        f.addRow("Cloud folder", row)
        f.addRow("", QLabel("Pick a folder inside OneDrive, Dropbox or Google Drive on each PC. The books themselves "
                            "are not uploaded – only your reading data.", objectName="hint", wordWrap=True))
        f.addRow("WebDAV address", self.dav_url)
        f.addRow("WebDAV user", self.dav_user)
        f.addRow("WebDAV password", self.dav_pass)
        f.addRow("", QLabel("WebDAV works with Nextcloud, ownCloud and most NAS boxes. The password is stored in the "
                            "app's settings file on this PC.", objectName="hint", wordWrap=True))
        return w

    def _player(self):
        from ..player_core import SUB_LANGS
        w = QWidget()
        f = QFormLayout(w)
        self.hwdec = QCheckBox("Use the graphics card to decode video (smoother 4K / HEVC / AV1, less CPU)")
        self.hwdec.setChecked(self.s.player_hwdec)
        self.max_vol = QSpinBox(minimum=100, maximum=300, value=self.s.player_max_volume, suffix=" %", singleStep=25)
        self.sub_lang = QComboBox()
        for name, code in SUB_LANGS:
            self.sub_lang.addItem(name, code)
        self.sub_lang.setCurrentIndex(max(0, self.sub_lang.findData(self.s.player_sub_lang)))
        self.audio_lang = QLineEdit(self.s.player_audio_lang, placeholderText="e.g. hin,eng  (empty = the file's default)")
        self.snap_dir = QLineEdit(self.s.player_snapshot_dir, placeholderText="Download folder\\Snapshots")
        b = QToolButton(icon=theme.icon("folder-outline"))
        b.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        b.clicked.connect(lambda: self._pick(self.snap_dir))
        row = QHBoxLayout()
        row.addWidget(self.snap_dir)
        row.addWidget(b)
        self.os_key = QLineEdit(self.s.opensubtitles_key, placeholderText="free API key")
        self.os_key.setEchoMode(QLineEdit.Password)
        self.os_user = QLineEdit(self.s.opensubtitles_user)
        self.os_pass = QLineEdit(self.s.opensubtitles_password)
        self.os_pass.setEchoMode(QLineEdit.Password)
        f.addRow("", self.hwdec)
        f.addRow("Maximum volume (boost)", self.max_vol)
        f.addRow("Subtitle language", self.sub_lang)
        f.addRow("Preferred audio language", self.audio_lang)
        f.addRow("Save snapshots to", row)
        f.addRow(QLabel("<b>OpenSubtitles.com (find subtitles online)</b>"))
        f.addRow("API key", self.os_key)
        f.addRow("User name (optional)", self.os_user)
        f.addRow("Password", self.os_pass)
        f.addRow("", QLabel("Create a free account on opensubtitles.com, then Profile → API consumers → New consumer to "
                            "get a key. Signing in gives more downloads per day.", objectName="hint", wordWrap=True))
        f.addRow(QLabel("<b>Continue where you stopped</b>"))              # Phase 64
        self.resume = QCheckBox("Files and web videos longer than a minute continue where you stopped")
        self.resume.setChecked(getattr(self.s, "player_resume", True))
        f.addRow("", self.resume)
        forget = QPushButton(theme.icon("history"), "Forget where I stopped in every file")
        forget.setToolTip("Forget where I stopped")

        def forget_all():
            from ..player_memory import shared
            n = shared().clear_positions()
            shared().save()
            forget.setText(f"Forgotten ({n})")
            forget.setEnabled(False)
        forget.clicked.connect(forget_all)
        f.addRow("", forget)
        f.addRow(QLabel("<b>Full screen</b>"))
        self.fs_osc = QCheckBox("Use mpv's own small control bar in full screen instead of the app's bar")
        self.fs_osc.setChecked(self.s.player_fs_osc)
        f.addRow("", self.fs_osc)
        f.addRow("", QLabel("Keyboard shortcuts: see “Help & tips” on the left.", objectName="hint"))
        return w

    def _player_keys(self):
        """Phase 63 – Help & tips: every shortcut of the app (the Player's and every tool's – the changeable ones
        can get other keys), the mouse and touchpad, and the short "how to use" notes that used to fill the tools'
        screens. "Show" narrows it to one part (a tool's Help & tips button opens it there)."""
        from .. import app_keys as ak
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Show"))
        self.keys_area = QComboBox()
        self.keys_area.addItem("Everything", "")
        self.keys_area.addItem("Player", "player")
        for key, name in ak.AREAS:
            self.keys_area.addItem(name, key)
        top.addWidget(self.keys_area, 1)
        self.help_find = QLineEdit()                          # (Phase 88: search the help)
        self.help_find.setPlaceholderText("Search the help – e.g. cut, subtitles, password")
        self.help_find.setClearButtonEnabled(True)
        top.addWidget(self.help_find, 1)
        lay.addLayout(top)
        self.tips_box = QGroupBox("How to use")              # (Phase 88: first – then the keys)
        tl = QVBoxLayout(self.tips_box)
        from PySide6.QtWidgets import QTextBrowser
        self.tips = QTextBrowser()
        self.tips.setOpenLinks(False)
        self.tips.setMinimumHeight(260)
        tl.addWidget(self.tips)
        lay.addWidget(self.tips_box)
        self.player_box = QGroupBox("Player")
        f = QFormLayout(self.player_box)
        self.jump_short = QSpinBox(minimum=1, maximum=600, value=self.s.player_jump_short, suffix=" s")
        self.jump_medium = QSpinBox(minimum=5, maximum=3600, value=self.s.player_jump_medium, suffix=" s",
                                    singleStep=15)
        f.addRow("Short jump", self.jump_short)
        f.addRow("Medium jump", self.jump_medium)
        self.shortcuts = ShortcutEditor(self.s.player_keys)
        f.addRow(self.shortcuts)
        lay.addWidget(self.player_box)
        self.app_keys_box = QGroupBox("The app and its tools")
        al = QVBoxLayout(self.app_keys_box)
        self.app_shortcuts = AppKeysEditor(self.s.app_keys)
        al.addWidget(self.app_shortcuts)
        lay.addWidget(self.app_keys_box)
        self.keys_area.currentIndexChanged.connect(self._keys_area_changed)
        self.help_find.textChanged.connect(self._keys_area_changed)
        self._keys_area_changed()
        return w

    def _keys_area_changed(self, _i=0):
        import html
        from .. import app_keys as ak
        area = self.keys_area.currentData() or ""
        words = [w for w in (self.help_find.text() if hasattr(self, "help_find") else "").lower().split() if w]
        self.player_box.setVisible(area in ("", "player") and not words)
        has_keys = self.app_shortcuts.show_area(area) > 0
        self.app_keys_box.setVisible(area != "player" and not words and has_keys)

        def hit(text: str) -> bool:
            low = text.lower()
            return all(w in low for w in words)
        parts = []
        for key, name in ak.AREAS:
            if area and key != area and not words:          # (Phase 88: a search looks through all of the help)
                continue
            mouse = [(g, d) for a, g, d in ak.MOUSE if a == key and (not words or hit(f"{g} {d} {name}"))]
            tips = [t for t in ak.TIPS.get(key, []) if not words or hit(f"{t} {name}")]
            if not mouse and not tips:
                continue
            parts.append(f"<h3>{html.escape(name)}</h3>")
            if mouse:
                parts.append("<table cellspacing='0' cellpadding='3'>" + "".join(
                    f"<tr><td><b>{html.escape(g)}</b></td><td>{html.escape(d)}</td></tr>" for g, d in mouse) +
                    "</table>")
            parts += [_tip_html(t) for t in tips]
        player_tips = [t for t in ak.TIPS.get("player", []) if not words or hit(t + " player")]
        if (area in ("", "player") or words) and player_tips:
            parts.append("<h3>Player – how to use</h3>" + "".join(f"<p>{html.escape(t)}</p>" for t in player_tips))
        if area in ("", "player") and not words:
            parts.append("<h3>Player</h3><table cellspacing='0' cellpadding='3'><tr><td><b>Mouse wheel</b></td>"
                         "<td>volume</td></tr><tr><td><b>Double-click the video</b></td><td>full screen</td></tr>"
                         "</table>")
        self.tips.setHtml("".join(parts) or ("<p>Nothing found – try other words.</p>" if words else
                                             "<p>Nothing more to know here.</p>"))
        self.tips_box.setVisible(bool(parts) or bool(words))

    def show_section(self, name: str, area: str = ""):
        """Open at a section (and, in Help & tips, at one part) – Phase 63."""
        name = {"Keys & tips": "Help & tips"}.get(name, name)     # (Phase 88: renamed)
        names = [self.sections.tabText(i) for i in range(self.sections.count())]
        if name in names:
            self.sections.setCurrentIndex(names.index(name))
        if name == "Help & tips" and area:
            i = self.keys_area.findData(area)
            if i >= 0:
                self.keys_area.setCurrentIndex(i)

    def _browser(self):
        from .. import native_host
        w = QWidget()
        f = QFormLayout(w)
        done = native_host.last_registered
        status = QLabel(("✓ Connected through the browser's own safe channel (native messaging) for: "
                         + ", ".join(done) + ".") if done else
                        "The browser link is set up when the app starts (native messaging).",
                        objectName="hint", wordWrap=True)
        f.addRow("Browser link", status)
        self.logins = QCheckBox("Use my browser's logins for links added in the app (pasted, Link Grabber…)")
        self.logins.setToolTip("Use the browser's login")
        self.logins.setChecked(self.s.browser_logins)
        f.addRow("", self.logins)
        self.http_api = QCheckBox("Also open the local HTTP port for an older extension version")
        self.http_api.setChecked(self.s.http_api)
        self.port = QSpinBox(minimum=1024, maximum=65000, value=self.s.server_port)
        self.port.setEnabled(self.s.http_api)
        f.addRow("", self.http_api)
        self.api_on = QCheckBox("Automation API for my own scripts (needs the token below – see API.md)")
        self.api_on.setChecked(self.s.api_enabled)
        self.api_tok = QLineEdit(self.s.api_token, readOnly=True, placeholderText="made when you switch the API on")
        self.api_tok.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        copy_b = QToolButton(icon=theme.icon("content-copy"))
        copy_b.setToolTip("Copy the token")
        new_b = QToolButton(icon=theme.icon("refresh"))
        new_b.setToolTip("New token")

        def new_token():
            import secrets
            self.api_tok.setText(secrets.token_urlsafe(32))

        def api_toggled(on):
            if on and not self.api_tok.text():
                new_token()
            self.port.setEnabled(on or self.http_api.isChecked())
        from PySide6.QtGui import QGuiApplication
        copy_b.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.api_tok.text()))
        new_b.clicked.connect(new_token)
        self.api_on.toggled.connect(api_toggled)
        self.http_api.toggled.connect(lambda on: self.port.setEnabled(on or self.api_on.isChecked()))
        self.port.setEnabled(self.s.http_api or self.s.api_enabled)
        tok_row = QHBoxLayout()
        tok_row.addWidget(self.api_tok)
        tok_row.addWidget(copy_b)
        tok_row.addWidget(new_b)
        f.addRow("", self.api_on)
        f.addRow("API token", tok_row)
        f.addRow("Local port", self.port)
        f.addRow("", QLabel("Command line (no token needed): <code>udp.bat add &lt;link&gt; --folder D:\\Films</code>, "
                            "<code>udp.bat list</code>, <code>udp.bat pause all</code> … – in the app's folder. "
                            "See API.md.", objectName="hint", wordWrap=True))
        text = QLabel(
            "<b>Install the browser extension (Chrome / Edge / Brave / Opera):</b><ol>"
            "<li>Open <code>chrome://extensions</code> (or <code>edge://extensions</code>)</li>"
            "<li>Turn on <b>Developer mode</b></li>"
            "<li>Click <b>Load unpacked</b> and choose the <code>browser_extension</code> folder "
            "(after an update: press <b>Reload</b> on the extension)</li></ol>"
            "Downloads started in the browser are then sent here automatically, and you get "
            "right-click menus: <i>Download with UDP</i>, <i>Grab all links on this page</i>, "
            "<i>Download video from this page</i>. The extension talks to the app through the browser's native "
            "messaging – no network port, and the app starts by itself when needed.<br><br><b>Firefox:</b> "
            "<code>about:debugging</code> → <i>This Firefox</i> → <i>Load Temporary Add-on</i> → pick "
            "<code>browser_extension_firefox\\manifest.json</code>.", wordWrap=True)
        f.addRow(text)
        b = QPushButton(theme.icon("folder-open-outline"), "Open extension folder")
        b.clicked.connect(lambda: system.open_path(str(app_root() / "browser_extension")))
        f.addRow(b)
        return w

    # --------------------------------------------------------------- helpers
    def _pick(self, edit):
        d = QFileDialog.getExistingDirectory(self, "Choose folder", edit.text())
        if d:
            edit.setText(d)

    def _update_ytdlp(self):
        self.ytv.setText("Updating yt-dlp…")
        self.upd_b.setEnabled(False)                 # one update at a time

        def done(r):
            self.upd_b.setEnabled(True)
            self.ytv.setText(r[1][:120])

        def fail(e):
            self.upd_b.setEnabled(True)
            self.ytv.setText(f"Update failed: {e}")
        run_in_thread(update_ytdlp, done, fail)

    def _save(self):
        """Phase 140: only the sections made in this window are read – in the others nothing can have changed."""
        if self.made("General") and not self.dl_dir.text().strip():
            QMessageBox.warning(self, "Settings", "Download folder can't be empty.")
            return
        for name, save in self.SAVERS:
            if self.made(name):
                getattr(self, save)(self.s)
        self.accept()

    SAVERS = (("General", "_save_general"), ("Connection", "_save_connection"),
              ("Video sites", "_save_media"), ("Torrents", "_save_torrents"),
              ("After download", "_save_after"), ("Rules", "_save_rules"),
              ("Scheduler", "_save_scheduler"), ("Browser", "_save_browser"),
              ("Remote", "_save_remote"), ("Library", "_save_library"),
              ("Player", "_save_player"), ("Help & tips", "_save_keys"))

    def _save_general(self, s: Settings) -> None:
        s.download_dir = self.dl_dir.text().strip()
        s.use_categories = self.cats.isChecked()
        s.article_format = self.art_fmt.currentData() or "pdf"
        s.max_parallel = self.parallel.value()
        s.connections = self.conns.value()
        s.speed_limit_kbps = self.limit.value()
        s.display_name = " ".join(self.your_name.text().split())[:40]
        if s.display_name:
            s.name_asked = True
        s.clipboard_monitor = self.clip.isChecked()
        s.clipboard_target = self.clip_target.currentData()
        s.downloads_after_add = self.go_there.isChecked()
        s.skin = self.skin.currentData()
        s.minimize_to_tray = self.tray.isChecked()
        s.notify_on_complete = self.notify.isChecked()
        s.start_minimized = self.startmin.isChecked()
        s.remember_layout = self.remember.isChecked()
        s.start_with_windows = self.autostart.isChecked()
        s.screen_text_hotkey = self.screen_key.isChecked()

    def _save_connection(self, s: Settings) -> None:
        s.mark_of_web = self.motw.isChecked()
        s.finder_scan_programs = self.scan_progs.isChecked()
        s.check_download_content = self.content_chk.isChecked()
        s.timeout = self.timeout.value()
        s.max_retries = self.retries.value()
        s.user_agent = self.ua.text().strip() or s.user_agent
        s.proxy = self.proxy.text().strip()
        s.verify_ssl = self.ssl.isChecked()

    def _save_media(self, s: Settings) -> None:
        s.media_format = self.fmt.currentData()
        s.media_subtitles = self.subs.isChecked()
        s.cookies_from_browser = self.cookies.currentData()

    def _save_torrents(self, s: Settings) -> None:
        s.torrent_seed_ratio = float(self.seed.value())
        s.torrent_upload_limit_kbps = self.up_limit.value()
        s.torrent_port = self.tport.value()
        s.torrent_choose_files = self.tchoose.isChecked()

    def _save_after(self, s: Settings) -> None:
        s.open_finished_in = self.open_in.currentData() or "rangvo"        # (Phase 102)
        s.pdf_open_as = self.pdf_as.currentData() or ""
        s.tidy_names = self.tidy.isChecked()
        s.auto_extract = self.extract.isChecked()
        s.delete_archive_after_extract = self.delarc.isChecked()
        s.archive_passwords = [p.strip() for p in self.pwds.toPlainText().splitlines() if p.strip()]
        s.converter_output_dir = self.conv_dir.text().strip()
        if not getattr(self, "_gpu_none", False):          # (nothing to use: the choice made before is kept)
            s.use_gpu = self.gpu.isChecked()

    def _save_rules(self, s: Settings) -> None:
        self.rules.save_into(s)

    def _save_scheduler(self, s: Settings) -> None:
        s.speed_rules = [{"start": st.time().toString("HH:mm"), "end": en.time().toString("HH:mm"),
                          "kbps": kb.value(), "days": days.currentData()}
                         for _h, st, en, kb, days in self.rule_rows]
        s.scheduler.enabled = self.sch_on.isChecked()
        s.scheduler.start_time = self.sch_start.time().toString("HH:mm")
        s.scheduler.stop_time = self.sch_stop.time().toString("HH:mm") if self.sch_stop_on.isChecked() else ""
        s.scheduler.days = [i for i, c in enumerate(self.day_boxes) if c.isChecked()]
        s.scheduler.after_queue_done = self.after.currentData()
        from ..busy import program_names
        s.busy_enabled = self.busy_on.isChecked()
        s.busy_fullscreen = self.busy_fs.isChecked()
        s.busy_programs = program_names(self.busy_progs.text())
        s.busy_action = self.busy_act.currentData()
        s.busy_kbps = self.busy_kb.value()

    def _save_browser(self, s: Settings) -> None:
        s.server_port = self.port.value()
        s.http_api = self.http_api.isChecked()
        s.api_enabled = self.api_on.isChecked()
        s.api_token = self.api_tok.text()
        s.browser_logins = self.logins.isChecked()

    def _save_remote(self, s: Settings) -> None:
        s.remote_enabled = self.r_on.isChecked()
        s.remote_port = self.r_port.value()
        s.remote_pin = self.r_pin.text()
        s.lan_allow_public = self.lan_public.isChecked()
        s.dlna_server = self.dlna_on.isChecked()
        s.dlna_folder = self.dlna_dir.text().strip()
        s.dlna_port = self.dlna_port.value()

    def _save_library(self, s: Settings) -> None:
        s.reading_goal_min = self.goal.value()
        s.library_popular = self.lib_pop.isChecked()
        s.library_news = self.lib_news.isChecked()
        s.library_stories = self.lib_stories.isChecked()
        s.library_google_news = self.lib_gnews.isChecked()
        s.library_details_online = self.lib_details.isChecked()
        s.reader_page_effect = self.page_effect.currentData()
        s.reader_page_turn = s.reader_page_effect != "none"
        s.reader_paper = self.paper_kind.currentData()
        s.reader_book_depth = self.book_depth.isChecked()
        s.google_books_key = self.gb_key.text().strip()[:100]
        s.add_downloads_to_library = self.lib_add.isChecked()
        s.library_skip_small = self.lib_small.isChecked()
        s.library_sync_folder = self.sync_dir.text().strip()
        s.webdav_url = self.dav_url.text().strip()
        s.webdav_user = self.dav_user.text().strip()
        s.webdav_password = self.dav_pass.text()

    def _save_player(self, s: Settings) -> None:
        s.player_hwdec = self.hwdec.isChecked()
        s.player_max_volume = self.max_vol.value()
        s.player_sub_lang = self.sub_lang.currentData()
        s.player_audio_lang = self.audio_lang.text().strip()
        s.player_snapshot_dir = self.snap_dir.text().strip()
        s.player_fs_osc = self.fs_osc.isChecked()
        s.player_resume = self.resume.isChecked()
        s.opensubtitles_key = self.os_key.text().strip()
        s.opensubtitles_user = self.os_user.text().strip()
        s.opensubtitles_password = self.os_pass.text()

    def _save_keys(self, s: Settings) -> None:
        s.player_jump_short = self.jump_short.value()
        s.player_jump_medium = self.jump_medium.value()
        s.player_keys = self.shortcuts.overrides()
        s.app_keys = self.app_shortcuts.overrides()

    def result_settings(self) -> Settings:
        return self.s


class KeyCaptureDialog(QDialog):
    """Press the new key (any key, also Esc or Space). The buttons are clicked with the mouse."""

    def __init__(self, action_label: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New key")
        self.key = ""
        self.cleared = False
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Press the key for <b>{action_label}</b>…<br>"
                             "<span style='color:gray'>You can use Ctrl, Alt and Shift with it.</span>"))
        row = QHBoxLayout()
        clear = QPushButton("No key")
        clear.setFocusPolicy(Qt.NoFocus)
        clear.clicked.connect(self._clear)
        cancel = QPushButton("Cancel")
        cancel.setFocusPolicy(Qt.NoFocus)
        cancel.clicked.connect(self.reject)
        for b in (clear, cancel):
            b.setAutoDefault(False)
            row.addWidget(b)
        lay.addLayout(row)

        # 106.1 (the owner: "Ctrl+9 / Alt keys don't record – the app's own keys take them"): while this window
        # waits for a key, no shortcut of the app may take it (Qt asks the window first – it says "mine"), and the
        # Windows-wide Ctrl+Alt+T is let go until the window closes
        self._paused: list = []
        from PySide6.QtWidgets import QApplication
        for w in QApplication.topLevelWidgets():
            hk = getattr(w, "_hotkey", None)
            if hk is not None and getattr(hk, "ok", False):
                hk.unregister()
                self._paused.append(hk)

    def done(self, r):
        for hk in self._paused:
            try:
                hk.register()
            except Exception:  # noqa: BLE001
                pass
        self._paused = []
        super().done(r)

    def _clear(self):
        self.cleared = True
        self.accept()

    def event(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.ShortcutOverride:   # (the app's shortcuts don't get this key)
            e.accept()
            return True
        if e.type() == QEvent.KeyPress:          # before the dialog uses Esc / Enter / Tab itself
            from ..player_keys import key_text
            k = key_text(e)
            if k:
                self.key = k
                self.accept()
            return True
        return super().event(e)


class AppKeysEditor(QWidget):
    """Phase 63: the shortcuts of the app and its tools (udp/app_keys.py). Changeable ones: click a key to change
    it; fixed ones (Delete, Esc, Enter – what Windows means by them) are shown greyed."""

    def __init__(self, overrides: dict):
        super().__init__()
        from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget
        from .. import app_keys as ak
        self.ak = ak
        self.map = ak.keymap(overrides)
        self.rows = list(ak.ACTIONS)
        self.table = QTableWidget(len(self.rows), 4)
        self.table.setHorizontalHeaderLabels(["Where", "Action", "Key", "Second key"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setMinimumHeight(380)
        self.table.cellClicked.connect(self._edit)
        reset = QPushButton(theme.icon("restore"), "Reset these keys to the defaults")
        reset.clicked.connect(self._reset)
        self.note = QLabel("Click a key to change it (greyed keys are fixed). New keys work in the main window at "
                           "once, in the tools the next time the app starts.", objectName="hint", wordWrap=True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.note)
        lay.addWidget(self.table)
        lay.addWidget(reset, 0, Qt.AlignLeft)
        self._fill()

    def _fill(self):
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QTableWidgetItem
        for r, (a, area, label, _d, changeable) in enumerate(self.rows):
            where = QTableWidgetItem(self.ak.AREA_NAMES.get(area, area).split(" – ")[-1])
            self.table.setItem(r, 0, where)
            self.table.setItem(r, 1, QTableWidgetItem(label))
            keys = self.map.get(a, [])
            for c in (2, 3):
                k = keys[c - 2] if len(keys) >= c - 1 else ""
                it = QTableWidgetItem(k or "—")
                it.setTextAlignment(Qt.AlignCenter)
                if changeable:
                    it.setToolTip("Click to change")
                else:
                    it.setForeground(QColor(theme.MUTED or "#888888"))
                    it.setToolTip("Fixed key")
                self.table.setItem(r, c, it)

    def show_area(self, area: str) -> int:
        """Only that part's keys; how many there are (Phase 88: a part with none hides the empty table)."""
        n = 0
        for r, (_a, ar, _l, _d, _c) in enumerate(self.rows):
            hide = bool(area) and ar != area
            self.table.setRowHidden(r, hide)
            n += not hide
        return n

    def _edit(self, row, col):
        a, _area, label, _d, changeable = self.rows[row]
        if not changeable:
            return
        if col < 2:
            col = 2
        dlg = KeyCaptureDialog(label, self)
        if not dlg.exec():
            return
        keys = list(self.map.get(a, []))
        while len(keys) < 2:
            keys.append("")
        if dlg.cleared:
            keys[col - 2] = ""
        else:
            k = dlg.key
            other = self.ak.clash(self.map, a, k)
            if other:
                if other not in self.ak.CHANGEABLE:
                    QMessageBox.information(self, "Key in use", f"{k} is already “{self.ak.LABELS[other]}” "
                                            "there, which can't be changed. Choose another key.")
                    return
                if QMessageBox.question(self, "Key in use", f"{k} is used for “{self.ak.LABELS[other]}”.\n\n"
                                        f"Use it for “{label}” instead?") != QMessageBox.Yes:
                    return
                self.map[other] = [x for x in self.map[other] if x != k]
            keys = [x if x != k else "" for x in keys]
            keys[col - 2] = k
        self.map[a] = [x for x in keys if x]
        self._fill()

    def _reset(self):
        self.map = self.ak.keymap({})
        self._fill()

    def overrides(self) -> dict:
        return self.ak.overrides(self.map)


class ShortcutEditor(QWidget):
    """The Player's key map: every action, two keys each. Click a key to change it."""

    def __init__(self, overrides: dict):
        super().__init__()
        from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget
        from .. import player_keys as pk
        self.pk = pk
        self.map = pk.keymap(overrides)
        self.table = QTableWidget(len(pk.ACTIONS), 3)
        self.table.setHorizontalHeaderLabels(["Action", "Key", "Second key"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setMinimumHeight(420)
        self.table.cellClicked.connect(self._edit)
        reset = QPushButton(theme.icon("restore"), "Reset all keys to the defaults")
        reset.clicked.connect(self._reset)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel("Click a key to change it. These keys work everywhere in the Player – also in full "
                             "screen and after clicking the video. Mouse: wheel = volume, double-click = full screen.",
                             objectName="hint", wordWrap=True))
        lay.addWidget(self.table)
        lay.addWidget(reset, 0, Qt.AlignLeft)
        self._fill()

    def _fill(self):
        from PySide6.QtWidgets import QTableWidgetItem
        for r, (a, label, _d) in enumerate(self.pk.ACTIONS):
            self.table.setItem(r, 0, QTableWidgetItem(label))
            keys = self.map.get(a, [])
            for c in (1, 2):
                k = keys[c - 1] if len(keys) >= c else ""
                it = QTableWidgetItem(k or "—")
                it.setTextAlignment(Qt.AlignCenter)
                it.setToolTip("Click to change")
                self.table.setItem(r, c, it)

    def _edit(self, row, col):
        if col == 0:
            col = 1
        a, label, _d = self.pk.ACTIONS[row]
        dlg = KeyCaptureDialog(label, self)
        if not dlg.exec():
            return
        keys = list(self.map.get(a, []))
        while len(keys) < 2:
            keys.append("")
        if dlg.cleared:
            keys[col - 1] = ""
        else:
            k = dlg.key
            other = next((o for o, ks in self.map.items() if o != a and k in ks), None)
            if other:
                if QMessageBox.question(self, "Key in use", f"{k} is used for “{self.pk.LABELS[other]}”.\n\n"
                                        f"Use it for “{label}” instead?") != QMessageBox.Yes:
                    return
                self.map[other] = [x for x in self.map[other] if x != k]
            keys = [x if x != k else "" for x in keys]         # not twice on the same action
            keys[col - 1] = k
        self.map[a] = [x for x in keys if x]
        self._fill()

    def _reset(self):
        self.map = self.pk.keymap({})
        self._fill()

    def overrides(self) -> dict:
        return self.pk.overrides(self.map)
