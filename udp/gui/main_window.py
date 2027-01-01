"""Main window.

Navigation is grouped by what you want to do, so every page has one clear job:

  DOWNLOAD        Downloads · Link Grabber · Find Files
  CONVERT & EDIT  Video & Audio · Images
  WATCH & READ    Player · Library & Reader

Each page has a header (title + one-line explanation) and only its own buttons. Settings and
About sit at the bottom of the navigation. Ctrl+1…9 switch pages in the menu's order (Phase 141; Find Files had Ctrl+9 – Ctrl+K before 106,
added in Phase 29 without moving the numbers of the other pages; Ctrl+K opens Find anything now).
"""
from __future__ import annotations

import dataclasses
import html
import logging
import os

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
                               QSizePolicy, QStackedWidget, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

from shiboken6 import isValid

from .. import APP_NAME, COPYRIGHT, HOME_PAGE, RELEASE, __version__, config, crash, packs
from .. import extra_tab
from .. import plugins as private_plugins
from ..converter import ConverterQueue
from ..detect import detect_kind
from ..grabber import links_from_text
from ..formats import IMAGE_INPUT_EXTS as IMAGE_EXTS
from ..manager import DownloadManager
from ..formats import BOOK_EXTS
from ..utils import CATEGORIES, extract_urls, human_speed, looks_like_file_url
from . import drops, theme
from .add_dialog import AddDialog
from .bridge import Bridge, run_in_thread
from .converter_tab import ConverterTab
from .downloads_view import DownloadsView
from .grabber_tab import GrabberTab
from .settings_dialog import SettingsDialog

log = logging.getLogger(__name__)

SPEED_CHOICES = [("No limit", 0), ("256 KB/s", 256), ("512 KB/s", 512), ("1 MB/s", 1024),
                 ("2 MB/s", 2048), ("5 MB/s", 5120), ("10 MB/s", 10240)]
MEDIA_EXTS = CATEGORIES["Video"] | CATEGORIES["Music"]

# key, label, icon, one-line description
NAV = [
    ("DOWNLOAD", [
        ("downloads", "Downloads", "download", "Everything you download – add links, pause, resume, schedule."),
        ("grabber", "Link Grabber", "link-variant",
         "Find files, videos and images on a page, a whole website, a playlist or a list of links."),
        ("search", "Find Files", "file-search-outline",
         "Type a few words (and a file type if you like) – free, legal files from open libraries, ready to download."),
    ]),
    ("CONVERT & EDIT", [
        ("video", "Video & Audio", "movie-edit-outline",
         "Edit videos on a multi-track timeline (cut, trim, arrange, mix sound, export) – and convert, compress, "
         "crop, rotate, speed, watermark, trim, merge or make GIFs from many files at once."),
        ("images", "Images", "image-edit-outline",
         "Convert, resize, crop, watermark and adjust many images at once."),
        ("pdf", "PDF Tools", "file-pdf-box",
         "Edit text & pictures, organise pages, merge, split, compress, convert, OCR, protect, redact, compare."),
    ]),
    ("WATCH & READ", [
        ("player", "Player", "play-circle-outline", "Play videos and music."),
        ("library", "Library & Reader", "bookshelf",
         "Your books, PDFs and comics – read, annotate, fill forms, listen, sync."),
    ]),
]


_TAB = extra_tab.tab()                    # 31 Dec 2026: a page only some copies have, at its place in the menu
if _TAB:
    NAV.insert([g for g, _items in NAV].index(_TAB.BEFORE), _TAB.NAV)


PAGE_MARGINS = (24, 16, 24, 12)          # Phase 67: room around every page


class MainWindow(QMainWindow):
    def __init__(self, manager: DownloadManager, converter: ConverterQueue, bridge: Bridge):
        super().__init__()
        self.m = manager
        self.conv = converter
        self.bridge = bridge
        self.s = manager.settings
        self.ignore_next_clipboard = ""
        self._add_dialog: AddDialog | None = None
        self._find_dialog = None                           # (Phase 87: Find anything, while it is open)
        self._quitting = False
        self._library = None
        self.remote = None
        self.dlna = None                                   # DLNA media server (Settings → Remote)

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(theme.app_icon())
        scr = QGuiApplication.primaryScreen()
        self.resize(*self.first_size(scr.availableGeometry().size() if scr is not None else None))
        self.setAcceptDrops(True)

        # pages that exist from the start (they receive events); the rest are built on first use
        self.downloads = DownloadsView(manager)
        self.grabber = GrabberTab(manager, self.s)
        self.converter_tab = ConverterTab(converter, self.s)
        self.downloads.convert_requested.connect(self.open_converter_with)
        self.downloads.selection_changed.connect(self._update_actions)
        self.downloads.find_moved_requested.connect(self.find_moved_files)     # 2.45.1
        self.downloads.renamed.connect(self._file_renamed)                     # Phase 139
        self.downloads.open_requested.connect(self.open_file_in_app)
        self.downloads.batch_requested.connect(self.open_files_batch)   # Phase 44: album tags / many books
        self.grabber.count_changed.connect(self._grabber_count)

        self.nav = QListWidget(objectName="mainNav")   # Phase 46: own colours (NAV_*), dark in the Paper skin
        self.nav.setFixedWidth(210)
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # (Phase 99: folded, a stray scroll bar showed)
        self.nav.installEventFilter(self)              # Phase 106: letters typed on the menu go to Find anything
        self.nav.viewport().installEventFilter(self)   # 106.1: the marks put right after each click
        from .side_menu import Edge, NavKeys, NavMark  # Phase 138: shortcuts shown, a gliding mark, the hidden menu
        self.nav.setItemDelegate(NavKeys(self.nav))
        self.nav_mark = NavMark(self.nav)
        self.stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        self.page_widgets: dict[str, QWidget] = {}
        self._list_again: bool | None = None     # Phase 140: _rebuild_downloads
        self._half_pages: dict = {}              # Phase 140: pages idle time has begun to make
        self._notes: dict[str, QLabel] = {}               # (Phase 132: "Opening …" on a page still being loaded)
        self.nav_items: dict[str, QListWidgetItem] = {}
        self.headers: dict[str, QWidget] = {}
        self._was_maximized = False
        self.private_plugins = private_plugins.discover()  # Phase 124.5: pages from the private plug-ins folder
        private_plugins.extend_nav(NAV, self.private_plugins)
        self._build_nav()
        self.apply_packs(switch=False)                     # Phase 74: pages of packs not chosen leave the sidebar
        self.nav.currentItemChanged.connect(self._nav_changed)

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        side = QWidget(objectName="navFrame")
        side.setAttribute(Qt.WA_StyledBackground, True)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(0)
        # 2.42.3: the logo drawn at its own size from the icon file (sharp at 100–200 % scaling) beside the name
        brand = QWidget()
        brand.setObjectName("brand")
        brand.setAttribute(Qt.WA_StyledBackground, True)
        brl = QHBoxLayout(brand)
        brl.setContentsMargins(16, 14, 10, 12)
        brl.setSpacing(10)
        self.brand_logo = QLabel()
        dpr = max(1.0, self.devicePixelRatioF())
        self.brand_logo.setPixmap(theme.app_icon().pixmap(QSize(30, 30), dpr))
        self.brand_logo.setFixedSize(30, 30)
        self.brand_name = QLabel(APP_NAME)
        self.brand_name.setObjectName("brandName")          # (Phase 95: styled by the skin – changes with it)
        brl.addWidget(self.brand_logo)
        brl.addWidget(self.brand_name, 1)
        sl.addWidget(brand)
        self.brand_lay = brl
        from .find_anything import SideFind                 # Phase 87: one box for every tool and file
        from .. import app_keys as _ak
        self.side_find = SideFind(self, (_ak.keys(self.s, "app.global_search") or ["Ctrl+Shift+F"])[0])
        fw = QWidget()
        fwl = QVBoxLayout(fw)
        fwl.setContentsMargins(12, 0, 12, 8)
        fwl.addWidget(self.side_find)
        self.find_b = QToolButton(icon=theme.icon("magnify", "NAV_TEXT"))   # (Phase 89: the folded menu's)
        self.find_b.setToolTip(self.side_find.toolTip())
        self.find_b.clicked.connect(self.find_anything)
        self.find_b.hide()
        fwl.addWidget(self.find_b, 0, Qt.AlignHCenter)
        self.find_lay = fwl
        sl.addWidget(fw)
        sl.addWidget(self.nav, 1)
        foot = QFrame(objectName="navFoot")                  # (Phase 95: styled by the skin – changes with it)
        from PySide6.QtWidgets import QBoxLayout
        fl = QBoxLayout(QBoxLayout.LeftToRight, foot)
        self.foot_lay = fl
        self.foot_buttons = []
        for text, icon, fn in (("Settings", "cog-outline", self.open_settings), ("About", "information-outline", self._about)):
            b = QToolButton(icon=theme.icon(icon, "NAV_TEXT"))
            b.setText(text)
            b.setToolTip(text)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.clicked.connect(fn)
            fl.addWidget(b)
            self.foot_buttons.append(b)
        # Phase 89: the Editor folds the menu to its icons (more room for the timeline); this opens or folds it
        self.fold_b = QToolButton(icon=theme.icon("chevron-double-left", "NAV_TEXT"))
        self.fold_b.setToolTip("Fold the menu")
        self.fold_b.clicked.connect(self._fold_clicked)
        self.fold_b.hide()
        self.hide_b = QToolButton(icon=theme.icon("dock-left", "NAV_TEXT"))      # Phase 138
        self.hide_b.clicked.connect(lambda: self.set_menu_hidden(not self.s.menu_hidden))
        self.brand_lay.addWidget(self.hide_b)
        self.brand_lay.addWidget(self.fold_b)               # (open menu: beside the name; folded: at the foot)
        sl.addWidget(foot)
        self._nav_compact = False
        side.setFixedWidth(210)
        self.side_nav = side
        self._menu_away = False                             # (Phase 138: full screen, focus mode)
        self.body_lay = bl
        bl.addWidget(side)
        right = QWidget()                                   # Phase 93: the page, and the next-step bar under it
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self.stack, 1)
        from .next_step import NextStepBar
        self.next_bar = NextStepBar(self.open_file_in_app)
        rl.addWidget(self.next_bar)
        bl.addWidget(right, 1)
        self.edge = Edge(self, body)
        self.setCentralWidget(body)
        self._show_menu()

        self._build_statusbar()
        self._build_tray()

        bridge.download_event.connect(self._on_download_event)
        bridge.convert_event.connect(self._on_convert_event)
        bridge.add_request.connect(self.handle_add_request)
        bridge.grab_request.connect(self.open_grabber_with)
        bridge.take_request.connect(self.handle_take_request)          # Phase 142
        bridge.show_window.connect(self.bring_to_front)
        manager.subscribe(lambda ev, it: bridge.download_event.emit(ev, it))
        converter.subscribe(lambda ev, job: bridge.convert_event.emit(ev, job))

        QGuiApplication.clipboard().dataChanged.connect(self._clipboard_changed)
        QShortcut(QKeySequence.Paste, self, activated=self._paste_shortcut)
        self._app_shortcuts: list = []
        self.apply_app_keys()                       # Phase 63: Ctrl+N, Ctrl+, … from Settings → Help & tips

        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        # pages in their own windows / panels, picture-in-picture, the remembered layout (Phase 25)
        from .layout import LayoutManager
        self.setDockNestingEnabled(True)
        self.layouts = LayoutManager(self)
        start = self.layouts.restore(self.s.window_layout) if self.s.remember_layout else ""
        if start and not packs.page_shown(self.s, start):
            start = ""
        self.show_page(start or self.first_page())
        self._update_actions()
        self.apply_remote()
        self.apply_dlna()
        self.apply_hotkey()                                # Phase 75: Ctrl+Alt+T anywhere – Copy text from the screen
        self._settings_repaired_note()
        self.start_idle_work()                             # Phase 92: pages made ahead, freezes noticed

    # ---- Phase 92: smooth on an ordinary CPU
    IDLE_ORDER = ("video", "video:editor", "pdf", "library", "player", "images", "search", "grabber", *(_TAB.PACK["pages"] if _TAB else ()))

    def start_idle_work(self) -> None:
        import os
        import sys
        from .idle_work import FreezeWatch, IdleBuilder, warm_parts
        # Phase 140: while a thread of the app was busy (reading folders, loading parts), the window got its turn only every
        # 5 ms, at each of hundreds of steps – a section of Settings took 0.2 s instead of 0.02. Now every millisecond.
        sys.setswitchinterval(0.001)
        self.idle = None
        if getattr(self.s, "prebuild_pages", True) and not os.environ.get("UDP_NO_IDLE_BUILD"):
            from .gc_guard import settle                 # (Phase 140: what was loaded, then the pages, set aside)
            self.idle = IdleBuilder([("settle", settle), *((k, (lambda k=k: self._prebuild(k))) for k in self.IDLE_ORDER),
                                     ("settle", settle)], self, warm=warm_parts())
        self.freeze_watch = None
        if not os.environ.get("UDP_NO_FREEZE_WATCH"):
            self.freeze_watch = FreezeWatch()

    def _prebuild(self, key: str) -> bool:
        """One step of idle work: make a page (or the Video page's Editor) that isn't made yet."""
        if key == "video:editor":
            vp = self.page_widgets.get("video")
            return bool(vp is not None and hasattr(vp, "prebuild") and vp.prebuild())
        steps = self._half_pages.get(key)                 # (Phase 140: one piece at a time)
        if steps is None:
            if key in self.page_widgets or key not in self.pages or not packs.page_shown(self.s, key):
                return False
            steps = self._half_pages[key] = self._page_steps(key)
        try:
            next(steps)
        except StopIteration:
            self._half_pages.pop(key, None)
        except Exception:
            self._half_pages.pop(key, None)                  # (opening the page starts afresh, and says what is wrong)
            raise
        return True

    def _settings_repaired_note(self):
        """Phase 61: settings that pointed into a test run's temporary folder were put back – said once, and saved."""
        from .. import config
        if not config.repaired:
            return
        names = {"download_dir": "the download folder", "scan_presets": "Scan & enhance's saved options",
                 "pdf_last_dir": "the PDF tools' last folder"}
        what = ", ".join(dict.fromkeys(names.get(k, k) for k in config.repaired))
        config.repaired.clear()
        try:
            config.save(self.s)
        except OSError:
            pass
        self.statusBar().showMessage(f"Put right: {what} pointed into a temporary test folder – set back to the "
                                     f"usual place ({self.s.download_dir}).", 20000)

    # ================================================================ navigation
    def _keys(self):
        return [k for _g, items in NAV for k, *_ in items]

    def _build_nav(self):
        for group, items in NAV:
            head = QListWidgetItem(group)
            head.setData(Qt.UserRole + 1, group)
            head.setFlags(Qt.NoItemFlags)
            head.setForeground(QColor_muted())
            f = head.font()
            f.setPointSizeF(8)
            f.setBold(True)
            head.setFont(f)
            self.nav.addItem(head)
            for key, label, icon, desc in items:
                it = QListWidgetItem(theme.icon(icon, "NAV_TEXT"), label)
                it.setData(Qt.UserRole, key)
                it.setData(Qt.UserRole + 1, label)
                self.nav.addItem(it)
                self.nav_items[key] = it
                holder = QWidget()
                QVBoxLayout(holder).setContentsMargins(0, 0, 0, 0)
                self.pages[key] = holder
                self.stack.addWidget(holder)

    # ---- Phase 74: feature packs
    def first_page(self) -> str:
        return next((k for k in self._keys() if packs.page_shown(self.s, k)), "downloads")

    def apply_packs(self, switch: bool = True) -> None:
        """Show the sidebar items of the chosen packs only (a heading goes when its whole group does)."""
        for group, items in NAV:
            any_shown = False
            for key, *_r in items:
                shown = packs.page_shown(self.s, key)
                self.nav_items[key].setHidden(not shown)
                any_shown |= shown
            head = next((self.nav.item(i) for i in range(self.nav.count()) if self.nav.item(i).data(Qt.UserRole + 1)
                         == group and not self.nav.item(i).data(Qt.UserRole)), None)
            if head is not None:
                head.setHidden(not any_shown)
        if switch:
            cur = self.current_page()
            if cur and not packs.page_shown(self.s, cur):
                self.show_page(self.first_page())

    def need_pack(self, pack_id: str) -> bool:
        """A job needs a pack that isn't chosen. 30 Dec 2026 (the owner: "a tool that is switched off hides its page, not its
        function … the side menu never changes unless he changes it himself"): it simply works, nothing is asked and
        nothing is added (before: "Add it now?" – and Yes put the pack's pages into the menu for good)."""
        if packs.is_chosen(self.s, pack_id):
            return True
        p = packs.BY_ID[pack_id]
        if not packs.missing(pack_id).ready:
            self.statusBar().showMessage(f"{p.name}: some parts aren't installed yet – Settings → Features & "
                                         "engines → Get what the ticked packs need.", 15000)
        else:
            self.statusBar().showMessage(f"{p.name} is open for this job – your menu stays as it is.", 8000)
        return True

    # ---- Phase 75: Copy text from the screen
    def open_screen_text(self) -> None:
        from . import screen_text
        screen_text.start(self, self.s)

    def apply_hotkey(self) -> None:
        """Ctrl+Alt+T anywhere in Windows (Settings → General) – said once when another program owns the key."""
        import sys
        if sys.platform != "win32":                       # (elsewhere the key works inside the app only)
            return
        from .hotkey import GlobalHotkey
        hk = getattr(self, "_hotkey", None)
        if hk is None:
            hk = self._hotkey = GlobalHotkey(lambda: QTimer.singleShot(0, self.open_screen_text))
            QApplication.instance().installNativeEventFilter(hk)
        hk.unregister()
        if getattr(self.s, "screen_text_hotkey", True) and not hk.register():
            self.statusBar().showMessage("Ctrl+Alt+T is used by another program – Copy text from the screen "
                                         "works inside the app and from the tray menu.", 15000)

    def ask_packs(self) -> None:
        """The first start of a fresh install (no installer choice): which parts of the app are wanted."""
        from .features_page import FeaturesDialog
        dlg = FeaturesDialog(self.s, self)
        dlg.exec()
        self.s.packs_asked = True
        config.save(self.s)
        self.apply_packs()
        QTimer.singleShot(300, self.show_welcome)          # (Phase 93: then where to start)
        need = [packs.BY_ID[p].name for p in packs.chosen(self.s) if not packs.missing(p).ready]
        if need:
            self.statusBar().showMessage("Some parts of " + ", ".join(need) + " aren't installed yet – Settings → "
                                         "Features & engines → Get what the ticked packs need.", 30000)

    def show_welcome(self, tries: int = 0) -> None:
        """Phase 93: the first-run card (once) – after any other question that is open."""
        import os
        if getattr(self.s, "welcome_shown", False) or not self.isVisible() or os.environ.get("UDP_NO_WELCOME"):
            return
        if QApplication.activeModalWidget() is not None and tries < 20:
            QTimer.singleShot(1500, lambda: self.show_welcome(tries + 1))
            return
        from .welcome import show_once
        show_once(self)

    def after_update(self, argv: list[str]) -> None:
        """31 Dec 2026, "Update Rangvo" (udp/self_update.py): the first start of a new version tells the change-over that all is well; a new
        version that didn't start is said in plain words; an ordinary start throws the old version away."""
        from .. import self_update
        if "--after-update" in argv:
            self_update.started()
            self.statusBar().showMessage(f"{APP_NAME} is up to date now: {RELEASE} (build {__version__}). "
                                         "What is new: Settings → Updates & health.", 30000)
        elif "--update-failed" in argv:
            box = QMessageBox(QMessageBox.Information, APP_NAME, self_update.why_failed(), QMessageBox.Ok, self)
            box.setAttribute(Qt.WA_DeleteOnClose)
            box.open()
        else:
            run_in_thread(self_update.tidy)

    def check_engine_updates(self) -> None:
        """At start: the engine update rule (Settings → Features & engines). Auto = install newer tested versions in
        the background; Tell me first = one message; Only when I ask = nothing."""
        from .. import engines
        rule = getattr(self.s, "engine_updates", "notify")
        if rule == "manual":
            return

        def work():
            found = engines.due(self.s)
            if found and rule == "auto":
                from .features_page import run_engine_job
                msgs = []
                for eid in found:
                    try:
                        if engines.ENGINES[eid].kind == "download":
                            msgs.append(run_engine_job(eid, None, None))
                        else:
                            msgs.append(engines.py_update(eid)[1])
                    except Exception as e:  # noqa: BLE001  (one failure doesn't stop the rest)
                        msgs.append(f"{engines.ENGINES[eid].name}: {e}")
                return found, msgs
            return found, []

        def done(r):
            found, msgs = r
            try:
                config.save(self.s)                              # (the time of the online check)
            except OSError:
                pass
            if not found:
                return
            engines.refresh()
            names = ", ".join(f"{engines.ENGINES[e].name} {v}" for e, v in found.items())
            self.statusBar().showMessage(
                ("Updated: " + " · ".join(m for m in msgs if m)) if msgs else
                f"Newer versions: {names} – Settings → Features & engines.", 30000)
        run_in_thread(work, done, lambda _m: None)

    def _header(self, key: str) -> QWidget:
        """Phase 67: one slim line – icon, the page's name and (muted, cut short when the window is narrow) what it
        is for – instead of a two-line title block."""
        label, icon, desc = next((l, i, d) for _g, items in NAV for k, l, i, d in items if k == key)
        h = QWidget()
        hl = QHBoxLayout(h)
        hl.setContentsMargins(0, 0, 0, 10)
        hl.setSpacing(10)
        ic = QLabel()
        theme.icon_pixmap(ic, icon, theme.ACCENT, size=22)
        title = QLabel(label, objectName="pageTitle")
        hl.addWidget(ic)
        hl.addWidget(title)
        hl.addSpacing(6)
        hl.addStretch(1)
        if key == "downloads":
            hl.addWidget(self._downloads_bar())
        from PySide6.QtWidgets import QToolButton
        hb = QToolButton(objectName="pageHelp")       # Phase 88: how to use this page – Settings → Help & tips
        hb.setIcon(theme.icon("help-circle-outline"))
        hb.setAutoRaise(True)
        hb.setToolTip("Help")
        hb.clicked.connect(lambda _c=False, k=key: self.open_help(k))
        hl.addWidget(hb, 0, Qt.AlignTop)
        hl.addWidget(self._layout_button(key), 0, Qt.AlignTop)
        return h

    def help_area(self, key: str) -> str:
        """Which part of Help & tips belongs to the page (and to the tool or tab open in it) – Phase 88."""
        if key == "video":
            vp = self.page("video")
            cur = vp.tabs.currentWidget() if vp is not None else None
            return ("quick" if cur is getattr(vp, "quick", None) else
                    "convert" if cur is getattr(vp, "converter", None) else "editor")
        if key == "pdf":
            tool = self.page("pdf").current_tool() if self.page("pdf") is not None else "edit"
            return {"edit": "pdf", "pages": "pages", "scan": "scan", "forms": "pdfx", "sign": "pdfx",
                    "batch": "pdfx", "review": "pdfx", "fillsign": "pdfx", "docinfo": "pdfx", "pagesetup": "pdfx",
                    "stamps": "pdfx", "standards": "pdfx"}.get(tool, "pdftools")
        return {"search": "finder", "library": "library"}.get(key, key)

    def open_help(self, key: str):
        try:
            area = self.help_area(key)
        except Exception:  # noqa: BLE001 – the page itself, then
            area = key
        self.open_settings(section="Help & tips", anchor=area)

    def _layout_button(self, key: str) -> QToolButton:
        b = QToolButton(icon=theme.icon("dock-window", theme.MUTED))
        b.setToolTip("Window layout")
        b.setAutoRaise(True)
        b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(b)
        m.aboutToShow.connect(lambda: self._fill_layout_menu(m, key))
        b.setMenu(m)
        return b

    def _fill_layout_menu(self, m: QMenu, key: str) -> None:
        lm = self.layouts
        mode = lm.mode.get(key)
        m.clear()

        def act(text, icon, fn, checked=None, enabled=True):
            a = m.addAction(theme.icon(icon), text, fn)
            if checked is not None:
                a.setCheckable(True)
                a.setChecked(checked)
            a.setEnabled(enabled)
            return a
        act("Open in its own window", "window-restore", lambda: lm.detach(key, "window"), mode == "window")
        act("Show as a panel in the main window", "dock-right", lambda: lm.detach(key, "panel"), mode == "panel")
        act("Back into the main window", "dock-window", lambda: lm.attach(key, show=True), enabled=mode is not None)
        m.addSeparator()
        act("Keep this window on top", "pin-outline", lambda: lm.set_on_top(key, not lm.on_top.get(key, False)),
            lm.on_top.get(key, False), enabled=mode == "window" and not (key == "player" and lm.in_pip))
        if key == "player":
            act("Picture in picture", "picture-in-picture-bottom-right", lambda: lm.pip(not lm.in_pip), lm.in_pip)
        m.addSeparator()
        menu_key = self._key_of("app.menu")                 # Phase 138
        act("Show the side menu" + (f"  ({menu_key})" if menu_key else ""), "dock-left",
            lambda: self.set_menu_hidden(not self.s.menu_hidden), not self.s.menu_hidden)
        act("Reset the whole layout", "restore", lm.reset)

    def layout_changed(self) -> None:
        """A page moved: keep the remembered layout up to date (written to disk on exit / close to tray)."""
        lm = getattr(self, "layouts", None)
        if lm is not None and self.s.remember_layout:
            self.s.window_layout = lm.save()
        if getattr(self, "fold_b", None) is not None:
            self.update_nav_fold()

    def _make_page(self, key: str):
        """The page's widget (the generator's result). Phase 140: the big ones in steps – a `yield` is where the window may
        answer in between."""
        if key == "downloads":
            return self.downloads
        if key == "grabber":
            return self.grabber
        if key == "search":
            from .finder_page import FinderPage
            p = FinderPage(self.m, self.s, library=self.library, in_steps=True)     # (Phase 105: "In your Library")
            while p.make_more():
                yield
            p.browsers = lambda: self.grabber.browser_link       # Phase 142
            return p
        if key == "video":
            from .video_editor import VideoPage
            vp = VideoPage(self.converter_tab, self.s, in_steps=True)
            while vp.make_more():
                yield
            vp.not_here.connect(self._not_for_this_page)         # (30 Dec 2026)
            vp.tabs.currentChanged.connect(lambda _i: self.update_nav_fold())   # Phase 89: Editor → folded menu
            return vp
        if key == "images":
            from .images_page import ImagesPage
            p = ImagesPage(self.s, in_steps=True)
            while p.make_more():
                yield
            p.not_here.connect(self._not_for_this_page)
            return p
        if _TAB and key in _TAB.PACK["pages"]:
            return _TAB.make_page(self)
        if key == "player":
            from .player_page import PlayerPage
            p = PlayerPage(self.s, in_steps=True)
            while p.make_more():
                yield
            p.immersive.connect(self._player_immersive)
            p.pip_requested.connect(lambda on: self.layouts.pip(on))
            p.not_here.connect(self._not_for_this_page)       # (30 Dec 2026)
            self.m.release_hooks.append(p.release_files)
            p.convert_requested.connect(self.open_converter_with)
            p.burn_subs_requested.connect(self.open_burn_subtitles)
            p.edit_requested.connect(lambda path: self.open_file_in_app(path, "edit"))
            return p
        if key == "library":
            from .library_page import LibraryPage
            p = LibraryPage(self.s, self.library(), in_steps=True)
            while p.make_more():
                yield
            p.pdf_tools.connect(self._pdf_from_reader)          # (Phase 109.5: with the way back)
            p.open_in_app.connect(self.open_file_in_app)       # Phase 42: shared "act on this file" verbs
            p.batch_requested.connect(self.open_files_batch)   # Phase 44: convert several books at once
            p.find_files.connect(self.find_free_copy)          # Phase 47: "Find a free copy"
            p.world_details.free.m = self.m                    # 30 Dec: … found, loaded and put on the shelf in place
            p.world_details.free.may_open_finder = lambda: packs.page_shown(self.s, "search")
            p.view_changed.connect(lambda: self.update_nav_fold())   # Phase 110: the menu folds while a book is open
            p.reader_focus.connect(self._reader_focus)         # Phase 110: focus mode – only the page
            self.m.release_hooks.append(p.release_files)
            return p
        if key == "pdf":
            from .pdf_page import PdfToolsPage
            p = PdfToolsPage(self.s, in_steps=True)
            while p.make_more():
                yield
            p.not_here.connect(self._not_for_this_page)       # (30 Dec 2026)
            p.back_requested.connect(self._back_to_reader)    # Phase 109.5: "← Back to the Reader"
            return p
        w = private_plugins.make_page(self.private_plugins, key, self)    # Phase 124.5
        if w is not None:
            return w
        raise KeyError(key)

    def _pdf_from_reader(self, path: str, tool: str) -> None:
        """Phase 109.5: Reader → PDF Tools ▾ – the PDF opens in that tool, and its top bar gets "← Back to the
        Reader · <book>" (the owner's recording: there was no way back but the folded menu's Library icon)."""
        self.open_file_in_app(path, "pdf:" + tool)
        pdf = self.page_widgets.get("pdf")
        if pdf is None or self.current_page() != "pdf":
            return
        lp = self.page_widgets.get("library")
        b = lp.lib.by_path(path) if lp is not None else None
        pdf.set_return(path, (b.title if b is not None and b.title else "") or
                       os.path.splitext(os.path.basename(path))[0])

    def _back_to_reader(self, path: str) -> None:
        """The book at the page it was left at – read again, so what PDF Tools saved shows."""
        self.show_page("library")
        lp = self.page_widgets.get("library")
        if lp is not None and self.current_page() == "library":
            lp.back_from_tools(path)

    def page(self, key: str) -> QWidget:
        """The page widget (built the first time it is needed)."""
        if key not in self.page_widgets:
            steps = self._half_pages.pop(key, None) or self._page_steps(key)
            for _ in steps:                            # (begun in idle time already: only what is left)
                pass
        return self.page_widgets[key]

    def _page_steps(self, key: str):
        """Phase 140: making a page, a piece at a time (idle time takes one piece, `page` all that are left)."""
        holder = self.pages[key]
        crash.step(f"making the page {key}")          # Phase 132: for the crash report
        work = self._make_page(key)
        w = None
        while w is None:
            with theme.building():
                try:
                    next(work)
                except StopIteration as done:
                    w = done.value
                    theme.style_lists(w)
            yield
        lay = holder.layout()
        self._opening_note(key, False)
        lay.setContentsMargins(*PAGE_MARGINS)
        head = self._header(key)
        lay.addWidget(head)
        lay.addWidget(w, 1)
        self.headers[key] = head
        self.page_widgets[key] = w
        if key == "video":
            self._tabs_in_header(head, w.tabs)
        if key == "images":                        # Phase 113: Convert | Enhance beside the name, like Video's
            head.layout().insertWidget(3, w.mode_bar, 0, Qt.AlignBottom)
            w.mode_top.hide()
        yield
        if self.current_page() != key:                 # (its style worked out now, not when it is first shown)
            holder.ensurePolished()
            lay.activate()
            if key not in ("player", "video"):         # (drawn once out of sight; not a page with a video window)
                yield
                if not holder.isVisible():
                    holder.resize(self.stack.size())
                    holder.grab()

    def finish_half_pages(self) -> None:
        """What idle time began is made to the end (before the skin changes, or the app closes)."""
        for key in list(self._half_pages):
            self.page(key)

    def _opening_note(self, key: str, on: bool) -> None:
        """Phase 132: "Opening …" in the middle of a page whose parts are still being loaded."""
        old = self._notes.pop(key, None)
        if old is not None:
            self.pages[key].layout().removeWidget(old)
            old.hide()
            old.deleteLater()
        if on:
            name = next((label for _g, items in NAV for k, label, *_ in items if k == key), key)
            self._notes[key] = n = QLabel(f"Opening {name}…", objectName="hint", alignment=Qt.AlignCenter)
            self.pages[key].layout().addWidget(n, 1)

    def _parts_coming(self, key: str) -> bool:
        """Its parts are just being loaded in the background (idle_work.WarmFiles) – the page opens when they are there,
        and the window goes on answering (Phase 132)."""
        warm = getattr(getattr(self, "idle", None), "warm", None)
        lm = getattr(self, "layouts", None)
        return (key not in self.page_widgets and warm is not None and warm.loading(key)
                and not (lm is not None and lm.is_detached(key)))

    def _open_when_loaded(self, key: str) -> None:
        if self._parts_coming(key):
            QTimer.singleShot(40, lambda: self._open_when_loaded(key) if not self._quitting else None)
        elif self.current_page() == key and key not in self.page_widgets:
            self.show_page(key)

    def _tabs_in_header(self, head: QWidget, tabs) -> None:
        """Phase 89: the page's tabs (Quick edit · Editor · Convert) beside its name – one row less above the
        timeline. The tab widget keeps its pages; its own bar is hidden and follows this one."""
        from PySide6.QtWidgets import QTabBar
        bar = QTabBar(objectName="headTabs")
        bar.setDrawBase(False)
        bar.setExpanding(False)
        for i in range(tabs.count()):
            bar.addTab(tabs.tabIcon(i), tabs.tabText(i))
        bar.setCurrentIndex(tabs.currentIndex())
        bar.currentChanged.connect(tabs.setCurrentIndex)
        tabs.currentChanged.connect(lambda i: bar.currentIndex() != i and bar.setCurrentIndex(i))
        tabs.tabBar().hide()
        hl = head.layout()
        hl.insertWidget(3, bar, 0, Qt.AlignBottom)
        head.tabs_bar = bar

    def _player_immersive(self, minimal: bool, fullscreen: bool):
        """Minimal view / full screen for the Player: hide everything except the video."""
        hide = minimal or fullscreen
        lm = getattr(self, "layouts", None)
        if lm is not None and lm.is_detached("player"):          # the Player has its own window / panel
            if "player" in self.headers:
                self.headers["player"].setVisible(not hide)
            self.pages["player"].layout().setContentsMargins(*((0, 0, 0, 0) if hide else PAGE_MARGINS))
            w = lm.windows.get("player")
            if fullscreen != bool(w is not None and w.isFullScreen()):
                lm.player_fullscreen(fullscreen)
            return
        self._menu_away = hide
        self.side_nav.setVisible(not hide and self.s.menu_hidden is not True)
        self._show_menu()
        self.statusBar().setVisible(not hide)
        if "player" in self.headers:
            self.headers["player"].setVisible(not hide)
        holder = self.pages["player"]
        holder.layout().setContentsMargins(*((0, 0, 0, 0) if hide else PAGE_MARGINS))
        if fullscreen and not self.isFullScreen():
            self._was_maximized = self.isMaximized()
            self.showFullScreen()
        elif not fullscreen and self.isFullScreen():
            self.showMaximized() if self._was_maximized else self.showNormal()

    def _reader_focus(self, on: bool):
        """Phase 110: the Reader's focus mode – the menu, the page header and the status bar go, the window fills the
        screen; leaving it (F11 / Esc, or closing the book) puts everything back."""
        lm = getattr(self, "layouts", None)
        own_window = lm is not None and lm.is_detached("library")
        if "library" in self.headers:
            self.headers["library"].setVisible(not on)
        self.pages["library"].layout().setContentsMargins(*((0, 0, 0, 0) if on else PAGE_MARGINS))
        if own_window:
            return
        self._menu_away = on
        self.side_nav.setVisible(not on and self.s.menu_hidden is not True)
        self._show_menu()
        self.statusBar().setVisible(not on)
        if on and not self.isFullScreen():
            self._reader_was_maximized = self.isMaximized()
            self._reader_fullscreen = True
            self.showFullScreen()
        elif not on and getattr(self, "_reader_fullscreen", False):
            self._reader_fullscreen = False
            if self.isFullScreen():
                self.showMaximized() if getattr(self, "_reader_was_maximized", True) else self.showNormal()

    def show_page(self, key: str):
        """Phase 95 (the owner's "Defective Selection": Images lit in the menu while PDF Tools showed): whatever
        happens – a pack not chosen, a page that couldn't be made – the menu ends up showing the page on screen."""
        from . import motion                             # Phase 138: the page before fades out over the new one
        was = self.current_page()
        pic = motion.photo(self.stack, was) if was and was != key else None
        stood = self.stack.mapTo(self, QPoint(0, 0))
        try:
            self._show_page(key)
            if self.current_page() != was:
                self.body_lay.activate()
                motion.fade(self.stack, pic, stood - self.stack.mapTo(self, QPoint(0, 0)))
        except Exception:  # noqa: BLE001
            log.exception("page %s couldn't be shown", key)
            self.statusBar().showMessage("That page couldn't be opened – the problem was written to the log.", 8000)
        finally:
            self._sync_nav()
            if self.edge.is_open:
                self.edge.shut()

    def _sync_nav(self) -> None:
        """The menu marks the page on screen – and only it. 106.1: clicking an item that folds or opens the menu
        moves every item; the mouse button, let go a moment later, was then over another item, which Qt selected too
        (another page marked while Library was open). The marks are put right after every click and every fold."""
        cur = self.current_page()
        it = self.nav_items.get(cur)
        if it is None:
            return
        if self.nav.currentItem() is not it or self.nav.selectedItems() != [it]:
            self.nav.blockSignals(True)
            self.nav.clearSelection()
            self.nav.setCurrentItem(it)
            it.setSelected(True)
            self.nav.blockSignals(False)
        self.nav_mark.follow()

    def _show_page(self, key: str):
        crash.step(f"page {key}")                        # Phase 132: for the crash report
        if not packs.page_shown(self.s, key):            # Phase 74: a page of a pack that isn't chosen
            owners = packs.pack_of_page(key)
            if not owners or not self.need_pack(owners[0]):
                return
        pl = self.page_widgets.get("player")
        lm = getattr(self, "layouts", None)
        if key != "player" and pl is not None and (pl.minimal or pl.fullscreen) and \
                not (lm is not None and lm.is_detached("player")):
            pl.minimal = pl.fullscreen = False
            pl.min_b.setChecked(False)
            pl._apply_view()
        lp = self.page_widgets.get("library")
        if key != "library" and lp is not None and getattr(lp.reader, "_focus", False):
            lp.reader.set_focus(False)                   # Phase 110: another page asked for (Ctrl+6 …) – focus mode ends
        if self._parts_coming(key):
            if key not in self._notes:
                self._opening_note(key, True)
                self.idle.warm.want(key)
                QTimer.singleShot(40, lambda: self._open_when_loaded(key))
        else:
            self.page(key)
        self.update_nav_fold(key)          # Phase 99: the menu folds / opens BEFORE the page shows – no jump after
        lm = getattr(self, "layouts", None)
        if lm is not None and lm.is_detached(key):
            self.stack.setCurrentWidget(lm.placeholders[key])      # ("Show it" / "Bring it back here")
            lm.focus(key)
        else:
            self.stack.setCurrentWidget(self.pages[key])
        self._fit_stack()
        self._forget_nav_hover()                        # (106.1: a page opened from elsewhere – no stale hover)
        it = self.nav_items[key]
        if self.nav.currentItem() is not it:
            self.nav.blockSignals(True)
            self.nav.setCurrentItem(it)
            self.nav.blockSignals(False)
        self.update_nav_fold()

    def _fit_stack(self) -> None:
        """Phase 106: only the page on screen sets the window's smallest size. (A stack of pages is as wide as its
        widest page – after PDF Tools, made for the folded menu, the window with the open menu needed 1,502 px on
        every page: wider than a 1366 screen.)"""
        cur = self.stack.currentWidget()
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            pol = QSizePolicy.Preferred if w is cur else QSizePolicy.Ignored
            if w.sizePolicy().horizontalPolicy() != pol:
                w.setSizePolicy(pol, pol)
        self.stack.updateGeometry()

    def current_page(self) -> str:
        cur = self.stack.currentWidget()
        for k, holder in self.pages.items():
            if cur is holder:
                return k
        lm = getattr(self, "layouts", None)
        return lm.holder_of(cur) if lm is not None else ""

    def _nav_changed(self, cur, _prev):
        if cur is not None and cur.data(Qt.UserRole):
            self.show_page(cur.data(Qt.UserRole))

    def _grabber_count(self, n: int):
        it = self.nav_items["grabber"]
        it.setData(Qt.UserRole + 1, f"Link Grabber   {n}" if n else "Link Grabber")
        if not self._nav_compact:
            it.setText(it.data(Qt.UserRole + 1))
        it.setToolTip(self._nav_tip(it))

    # ---- Phase 89: the side menu folded to its icons (the Editor)
    def editor_open(self) -> bool:
        return self.fold_place() == "editor"

    def fold_place(self, key: str | None = None) -> str:
        """Phase 99: the wide workspaces where the side menu folds to its icons – "editor" (Video & Audio's
        Editor, Phase 89) or "pdf" (PDF Tools) – or "" elsewhere. `key`: the page about to be shown."""
        key = key or self.current_page()
        lm = getattr(self, "layouts", None)
        if lm is not None and lm.is_detached(key):
            return ""
        if key == "video":
            vp = self.page_widgets.get("video")
            return "editor" if vp is not None and vp.editor_shown() else ""
        if key == "library":                                 # Phase 110: … and the Reader, while a book is open
            lp = self.page_widgets.get("library")
            return "reader" if lp is not None and lp.reader_open() else ""
        return "pdf" if key == "pdf" else ""

    def _fold_setting(self, place: str) -> str:
        return {"editor": "editor_fold_nav", "pdf": "pdf_fold_nav", "reader": "reader_fold_nav",
                "small": "small_fold_nav"}.get(place, "")

    # ---- Phase 138: the menu hidden, slid in from the edge, folded by itself in a small window
    SMALL_WINDOW = 1250                                  # (the Library with the open menu needs 1231)

    def _fold_reason(self, key: str | None = None) -> str:
        """Why the menu may fold now: a wide workspace (`fold_place`), or a window too small for both."""
        if self.s.menu_hidden:
            return ""                                     # (slid in over the page it has its full width)
        return self.fold_place(key) or ("small" if self._is_small() else "")

    @staticmethod
    def first_size(room) -> tuple[int, int]:
        """The window's first size: 1320 × 820, less on a small screen (it opened wider than a 1366 screen at
        125 %). Under 1000 px it isn't a real screen (the tests')."""
        if room is None or room.width() < 1000:
            return 1320, 820
        return min(1320, room.width() - 20), min(820, room.height() - 50)

    def _is_small(self) -> bool:
        scr = self.screen()
        room = scr.availableGeometry().width() if scr is not None else 0
        return self.width() < self.SMALL_WINDOW or 1000 <= room < self.SMALL_WINDOW

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if getattr(self, "edge", None) is not None and getattr(self, "layouts", None) is not None:
            small = self._is_small()
            if small != getattr(self, "_small", False):
                self._small = small
                self.update_nav_fold()
            self._fit_menu()

    def _fit_menu(self) -> None:
        """Closer rows in a low window (1366 × 768 at 125 % is 614 high), so no icon hides behind a scroll bar."""
        low = self.height() < 700
        if low == getattr(self, "_menu_low", False):
            return
        self._menu_low = low
        for it in self.nav_items.values():
            it.setSizeHint(QSize(1, 31) if low else QSize())
        self.nav.doItemsLayout()
        self.nav_mark.follow(False)

    def set_menu_hidden(self, on: bool) -> None:
        """The menu away altogether (Ctrl+\\, the button at its foot): the page gets its room, the left edge slides
        it in when it is wanted. Remembered."""
        from . import motion
        body = self.centralWidget()
        seen = self.side_nav.isVisible() and not self.edge.is_open
        w = self.side_nav.width()
        old = motion.photo(body, "", QRect(0, 0, w, body.height())) if on and seen else None
        self.edge.shut(at_once=True)
        self.s.menu_hidden = bool(on)
        self.update_nav_fold()
        if on and self.isVisible() and not self._menu_away:
            key = self._key_of("app.menu")
            self.statusBar().showMessage("Menu hidden. Point at the left edge to see it"
                                         + (f", {key} brings it back." if key else "."), 8000)
        elif not on:
            self.statusBar().clearMessage()
        self._show_menu()
        if old is not None:
            motion.Picture(body, old, QRect(0, 0, w, body.height()), "wipe", motion.MENU_MS, w, 0)
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001 – it is remembered for this run anyway
            log.debug("the hidden menu wasn't saved", exc_info=True)

    def _show_menu(self) -> None:
        """The menu and the strip at the edge as they should be now (hidden, or a full-screen view)."""
        self.edge.shut(at_once=True)
        hidden = bool(self.s.menu_hidden)
        if not hidden:
            self.menu_in_layout(True)
        self.side_nav.setVisible(not hidden and not self._menu_away)
        self.edge.setGeometry(0, 0, self.edge.WIDTH, self.centralWidget().height() if self.centralWidget() else 400)
        self.edge.setVisible(hidden and not self._menu_away)
        self.edge.raise_()
        self.centralWidget().layout().activate()

    def menu_in_layout(self, on: bool) -> None:
        """Beside the page (in the window's layout), or free to lie over it."""
        there = self.body_lay.indexOf(self.side_nav) >= 0
        if on and not there:
            self.body_lay.insertWidget(0, self.side_nav)
        elif there and not on:
            self.body_lay.removeWidget(self.side_nav)

    def _key_of(self, action: str) -> str:
        from .. import app_keys as ak
        return (ak.keys(self.s, action) or [""])[0]

    def _nav_tip(self, it) -> str:
        """A folded item's name on hover (`NavKeys` adds the shortcut); an open menu shows both already."""
        return (it.data(Qt.UserRole + 1) or "") if self._nav_compact else ""

    def _show_keys(self) -> None:
        """The menu's shortcuts, as they are set now."""
        from .side_menu import KEY_ROLE
        action = self._page_actions()
        for k, it in self.nav_items.items():
            it.setData(KEY_ROLE, self._key_of(action[k]) if k in action else "")
            it.setToolTip(self._nav_tip(it))
        key = self._key_of("app.menu")
        self.hide_b.setToolTip(f"Hide the menu ({key})" if key else "Hide the menu")
        self.edge.set_tip(key)

    def _numbered_pages(self) -> list[str]:
        """The pages in the menu's order: the nth has Ctrl+n (Phase 141: Find Files too)."""
        return self._keys()[:9]

    def _page_actions(self) -> dict[str, str]:
        """page -> its action's id (app_keys.PAGES: each page keeps its own, so a key someone changed stays with its page)."""
        from .. import app_keys as ak
        return {page: action for page, action, _label in ak.PAGES}

    def update_nav_fold(self, key: str | None = None) -> None:
        place = self._fold_reason(key)
        self.fold_b.setVisible(bool(place))
        self.hide_b.setVisible(not place)                    # (Phase 138: room for one button beside the name)
        self.set_nav_compact(bool(place) and bool(getattr(self.s, self._fold_setting(place), True)))

    def _fold_clicked(self) -> None:
        name = self._fold_setting(self._fold_reason())
        if not name:
            return
        setattr(self.s, name, not self._nav_compact)
        from .. import config
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001 – it is remembered for this run anyway
            pass
        self.update_nav_fold()

    def set_nav_compact(self, on: bool) -> None:
        if on == self._nav_compact:
            return
        from . import motion                             # Phase 138: the menu is there at once, a picture slides
        body, edge, pic = self.centralWidget(), self.side_nav.width(), None
        if body is not None and self.side_nav.isVisible() and not self.edge.is_open:
            # (folding: the old menu goes; opening: the strip of page that was there goes)
            area = QRect(0, 0, 210, body.height()) if on else QRect(64, 0, 146, body.height())
            pic = motion.photo(body, "", area)
        self._nav_compact = on
        w = 64 if on else 210
        self.side_nav.setFixedWidth(w)
        self.nav.setFixedWidth(w)
        self.brand_name.setVisible(not on)
        self.brand_lay.setContentsMargins(*((17, 14, 17, 12) if on else (16, 14, 10, 12)))
        self.side_find.setVisible(not on)
        self.find_b.setVisible(on)
        self.find_lay.setContentsMargins(*((0, 0, 0, 8) if on else (12, 0, 12, 8)))
        from PySide6.QtWidgets import QBoxLayout
        self.foot_lay.setDirection(QBoxLayout.TopToBottom if on else QBoxLayout.LeftToRight)
        for b in self.foot_buttons:
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if on else Qt.ToolButtonTextBesideIcon)
        (self.foot_lay if on else self.brand_lay).addWidget(self.fold_b)
        self.fold_b.setIcon(theme.icon("chevron-double-right" if on else "chevron-double-left", "NAV_TEXT"))
        self.fold_b.setToolTip("Open the menu" if on else "Fold the menu")
        for i in range(self.nav.count()):
            it = self.nav.item(i)
            full = it.data(Qt.UserRole + 1) or ""
            if it.data(Qt.UserRole):
                it.setText("" if on else full)
                it.setToolTip(self._nav_tip(it))
            else:                                           # a group heading: a thin gap while folded
                it.setText("" if on else full)
                it.setSizeHint(QSize(1, 8) if on else QSize())
        # 106.1 (the owner: another page "stays highlighted while Library is open"): folding moves every item, so
        # the pointer – still where you clicked – was suddenly over another item, which took the hover colour. The
        # hover is forgotten until the mouse really moves again.
        QTimer.singleShot(0, self._forget_nav_hover)
        QTimer.singleShot(0, self._sync_nav)
        QTimer.singleShot(0, lambda: isValid(self.nav_mark) and self.nav_mark.follow(False))
        if pic is not None:
            motion.Picture(body, pic, area, "wipe", motion.MENU_MS, edge, w, "left" if on else "right")

    def _forget_nav_hover(self) -> None:
        vp = self.nav.viewport()
        QApplication.sendEvent(vp, QEvent(QEvent.Leave))
        vp.update()

    def library(self):
        if self._library is None:
            from ..library import Library
            self._library = Library()
        return self._library

    # ================================================================ downloads bar
    def _downloads_bar(self) -> QWidget:
        w = QWidget()
        l = QHBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)

        def btn(text, icon, fn, tip, primary=False):
            b = QPushButton(theme.icon(icon, "ON_ACCENT" if primary else theme.TEXT), text,
                            objectName="primary" if primary else "")
            b.setToolTip(tip)
            b.clicked.connect(fn)
            l.addWidget(b)
            return b

        btn("Add links", "plus", lambda: self.open_add_dialog(), "Add one or more links (Ctrl+N)", True)
        self.a_resume = btn("Resume", "play", lambda: self.downloads.start_items(self.downloads.selected()),
                            "Resume")
        self.a_pause = btn("Pause", "pause", lambda: self.downloads.pause_items(self.downloads.selected()),
                           "Pause the selected downloads")
        self.a_remove = btn("Remove", "delete-outline", self._remove_selected, "Remove the selected downloads (Del)")
        more = QToolButton(icon=theme.icon("dots-horizontal"))
        more.setText("More")
        more.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        more.setPopupMode(QToolButton.InstantPopup)
        mm = QMenu(self)
        mm.addAction(theme.icon("play-circle-outline"), "Resume all", self.m.resume_all)
        mm.addAction(theme.icon("pause-circle-outline"), "Pause all", self.m.pause_all)
        self.a_queue = mm.addAction(theme.icon("playlist-play"), "Stop queue", self._toggle_queue)
        mm.addSeparator()
        mm.addAction(theme.icon("folder-search-outline"), "Find moved files…", self.find_moved_files)
        mm.addAction(theme.icon("broom"), "Remove finished from the list", self.m.clear_completed)
        more.setMenu(mm)
        l.addWidget(more)
        QShortcut(QKeySequence.Delete, self.downloads, activated=self._remove_selected,
                  context=Qt.WidgetWithChildrenShortcut)
        return w

    # ================================================================ status bar & tray
    def _build_statusbar(self):
        sb = self.statusBar()
        self.speed_label = QLabel()
        self.active_label = QLabel()
        self.queue_label = QLabel()
        self.rule_label = QLabel(objectName="hint")
        self.limit_combo = QComboBox()
        for label, v in SPEED_CHOICES:
            self.limit_combo.addItem(theme.icon("speedometer", theme.MUTED), label, v)
        idx = self.limit_combo.findData(self.s.speed_limit_kbps)
        if idx < 0:
            self.limit_combo.addItem(f"{self.s.speed_limit_kbps} KB/s", self.s.speed_limit_kbps)
            idx = self.limit_combo.count() - 1
        self.limit_combo.setCurrentIndex(idx)
        self.limit_combo.currentIndexChanged.connect(self._limit_changed)
        # Phase 106: the left of the bar says where you are on the page (the Reader: page and %; PDF Tools: page,
        # size, zoom, objects); downloads show their speed only while something downloads, the Limit box only on
        # Downloads and the Link Grabber
        self.page_label = QLabel(objectName="hint")
        self.page_label.setTextFormat(Qt.PlainText)
        sb.addWidget(self.page_label, 1)
        self.limit_label = QLabel("Limit:")
        for w in (self.active_label, self.queue_label, self.speed_label, self.rule_label):
            sb.addPermanentWidget(w)
        sb.addPermanentWidget(self.limit_label)
        sb.addPermanentWidget(self.limit_combo)
        gap = QWidget()                                     # (Phase 138: "remote on" touched the window's edge)
        gap.setFixedWidth(8)
        sb.addPermanentWidget(gap)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(theme.app_icon(), self)
        menu = QMenu()
        menu.addAction(theme.icon("window-restore"), "Open", self.bring_to_front)
        menu.addAction(theme.icon("plus-circle"), "Add links…", lambda: self.open_add_dialog())
        menu.addAction(theme.icon("text-recognition"), "Copy text from the screen…",
                       lambda: self.open_screen_text())                      # (Phase 75)
        menu.addSeparator()
        menu.addAction(theme.icon("play-circle-outline"), "Resume all", self.m.resume_all)
        menu.addAction(theme.icon("pause-circle-outline"), "Pause all", self.m.pause_all)
        menu.addSeparator()
        menu.addAction(theme.icon("power"), "Exit", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda r: self.bring_to_front() if r in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.tray.messageClicked.connect(self._tray_clicked)
        if tray_allowed():
            self.tray.show()
        self._tray_target = ""

    def _tray_clicked(self):
        self.bring_to_front()
        if self._tray_target:
            self.show_page(self._tray_target)
            if self._tray_target == "video":                # conversions live on the "Convert & batch" tab
                self.page("video").show_convert()

    # ================================================================ actions
    def show_downloads(self):
        self.show_page("downloads")

    def links_added(self, n: int) -> None:
        """30 Dec 2026: links were added – the Downloads page opens, or you stay and a bar says so (Add download's tick, Settings)."""
        if getattr(self.s, "downloads_after_add", False):
            self.show_downloads()
        elif self.current_page() != "downloads" and n:
            said = "The download is added" if n == 1 else f"{n} downloads are added"
            if not self.next_bar.told(said, "Show", "download", self.show_downloads):
                self.statusBar().showMessage(said + ".", 8000)

    def open_add_dialog(self, text: str | None = None, extra: dict | None = None):
        if text is None:
            clip = QGuiApplication.clipboard().text()
            text = "\n".join(extract_urls(clip)) if clip else ""
        if self._add_dialog and self._add_dialog.isVisible():
            self._add_dialog.note_request(extra)           # (Phase 134: before the text – it decides the kind)
            cur = self._add_dialog.urls.toPlainText().strip()
            if text and text not in cur:
                self._add_dialog.urls.setPlainText((cur + "\n" + text).strip())
            self._add_dialog.raise_()
            self._add_dialog.activateWindow()
            return
        dlg = AddDialog(self.m, self.s, text, extra, self)
        dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        dlg.open_grabber.connect(self.open_grabber_with)
        dlg.finished.connect(lambda _r: setattr(self, "_add_dialog", None))
        self._add_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        dlg.accepted.connect(lambda: self.links_added(dlg.added))

    @Slot(object)
    def open_grabber_with(self, req):
        if isinstance(req, dict):
            url, cookies, links = req.get("url", ""), req.get("cookies", ""), req.get("links") or None
            images = bool(req.get("images"))
        else:
            url, cookies, links, images = req, "", None, False
        self.bring_to_front()
        self.show_page("grabber")
        self.grabber.set_input(url, auto=True, cookies=cookies, links=links, images=images)

    def open_burn_subtitles(self, video: str, sub: str = ""):
        """Phase 66: the converter, set to Burn in subtitles for this video (and this subtitle file)."""
        self.open_converter_with([video])
        self.converter_tab.preset_burn(sub)

    def open_converter_with(self, paths: list):
        self.show_page("video")
        self.page("video").show_convert()
        self.converter_tab.add_files(paths)

    def open_files_batch(self, paths: list, where: str):
        """Phase 44: "tags" → the tag & cover editor, "ebook" → the e-book converter (one file or many)."""
        paths = [p for p in paths if p and os.path.exists(p)]
        if not paths:
            return
        from .format_tools import EbookConvertDialog, TagsDialog
        if where == "tags":
            TagsDialog(self, paths).exec()
        elif where == "ebook":
            EbookConvertDialog(self, paths, open_fn=self.open_file_in_app,
                               add_to_library=lambda outs: self.page("library").add_paths(outs)).exec()

    # ---------------------------------------------------------------- Phase 87: Find anything
    def find_anything(self, text: str = ""):
        """Find anything (Ctrl+K or Ctrl+Shift+F, or the box at the top of the side bar): tools, actions and your files."""
        from .find_anything import FindAnything
        dlg = FindAnything(self, text)
        self._find_dialog = dlg
        dlg.exec()
        self._find_dialog = None

    def go(self, target: str) -> str:
        """Take the user to a tool – `target` from udp/commands.py (page:, pdf:, video:, convert:, preset:, smart:,
        sound:, images:, settings:, player:, action:). Returns a line for the status bar ("" when there is none)."""
        kind, _, arg = target.partition(":")
        if kind == "page":
            self.show_page(arg)
        elif kind == "pdf":
            self.show_page("pdf")
            if self.current_page() == "pdf":
                self.page("pdf").show_tool(arg)
        elif kind in ("video", "convert", "preset", "smart", "sound", "quick"):
            self.show_page("video")
            if self.current_page() != "video":
                return ""                                   # (the Media part isn't chosen – it asked)
            vp = self.page("video")
            if kind == "video":
                {"quick": lambda: vp.tabs.setCurrentWidget(vp.quick), "editor": vp.show_editor,
                 "convert": vp.show_convert}[arg]()
            elif kind == "quick":                           # Quick edit with a purpose, or with one step only
                q = vp.quick
                vp.tabs.setCurrentWidget(q)
                from .quick_edit import PURPOSES, STEPS
                if arg in PURPOSES:
                    q.choose_purpose(arg)
                    return f"Quick edit – {PURPOSES[arg][0]}: drop your video, then Make my video"
                q.choose_purpose("look")
                for k, row in q.rows.items():
                    row.tick.setChecked(k == arg)
                q._refresh()
                name = next((r[2] for r in STEPS if r[0] == arg), arg)
                return f"Quick edit – only “{name}” is ticked: drop your video, then Make my video (tick more if you like)"
            elif kind in ("convert", "preset"):
                vp.show_convert()
                ct = vp.converter
                op = "convert" if kind == "preset" else arg
                ct.op.setCurrentIndex(max(0, ct.op.findData(op)))
                if kind == "preset":
                    ct.preset.setCurrentIndex(max(0, ct.preset.findData(arg)))
                return "Add your files on the left, then Start"
            else:
                vp.show_editor()
                ed = vp.editor
                picked = [i for i in ed.timeline.selected if any(c.id == i for c in ed.project.clips)]
                whole = arg in ("short", "clean", "montage", "beats", "duck", "loudness")
                if picked or (whole and ed.project.clips):
                    if whole and not picked and arg not in ("duck", "loudness"):
                        ed.timeline.set_selection({c.id for c in ed.project.clips
                                                   if not ed.project.media_of(c).generated})
                    (ed.sound_tool if kind == "sound" else ed.smart)(arg)
                    return ""
                from .video_editor import SmartDialog
                name = SmartDialog.TITLES.get(arg, arg)
                msg = (f"Add your video (Add media…), then click its clip – {name} is under One-click fixes"
                       if not ed.project.clips else f"Click a clip on the timeline – {name} is under One-click fixes")
                ed.say(msg)
                return msg
        elif kind == "images":
            self.show_page("images")
            if self.current_page() == "images":
                ip = self.page("images")
                if arg == "enhance":                        # Phase 113
                    ip.show_enhance()
                    return "Open or drop a photo, then Enhance"
                ip.show_mode("convert")
                names = [ip.tabs.tabText(i).replace("&&", "&") for i in range(ip.tabs.count())]
                if arg in names:
                    ip.tabs.setCurrentIndex(names.index(arg))
                return "Add your pictures, choose the settings, then Start"
        elif kind == "player":
            self.show_page("player")
            if self.current_page() == "player":
                pl = self.page("player")
                names = pl._side_names        # (Phase 139: in a narrow panel only the open tab shows its name)
                if arg in names:
                    pl.side.setCurrentIndex(names.index(arg))
                    pl.side.show()
        elif kind == "settings":
            self.open_settings(arg)
        elif kind == "action":
            if arg == "add_links":
                self.open_add_dialog()
            elif arg == "moved":
                self.show_page("downloads")
                self.find_moved_files()
            elif arg == "screen_text":
                self.open_screen_text()
            elif arg == "speed":
                self.show_page("downloads")
                self.limit_combo.setFocus()
                self.limit_combo.showPopup()
            elif arg == "files":
                self.find_anything()
        return ""

    def open_global_search(self):
        """(Phase 87: Find anything also finds the files – Ctrl+Shift+F opens it.)"""
        self.find_anything()

    def pdf_where(self) -> str:
        """Phase 102 (the owner: PDFs opened in PDF Tools turned up in Continue reading): a PDF opened from outside
        (Explorer, a drop, Downloads, Find anything) – read it in the Library or edit it in PDF Tools? Asked the
        first time and remembered (Settings → After download can change it). "" = not now."""
        how = getattr(self.s, "pdf_open_as", "") or ""
        if how in ("read", "edit"):
            return "library" if how == "read" else "pdf:edit"
        box = QMessageBox(QMessageBox.Question, "Open a PDF", "How do you want to open PDFs?", parent=self)
        box.setInformativeText("Rangvo remembers your answer – change it any time in Settings → After download.")
        read = box.addButton("Read it", QMessageBox.AcceptRole)
        edit = box.addButton("Edit it", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() not in (read, edit):
            return ""
        self.s.pdf_open_as = "read" if box.clickedButton() is read else "edit"
        from .. import config
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001 – remembered for this run anyway
            pass
        return "library" if self.s.pdf_open_as == "read" else "pdf:edit"

    def open_file_in_app(self, path: str, where: str = ""):
        """Open a downloaded / dropped file in the right page."""
        if path and "://" not in path and not os.path.exists(path):
            from .files import _missing
            _missing(self, path)
            return
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pdf" and not where:
            where = self.pdf_where()                        # Phase 102: read it or edit it – asked once
            if not where:
                return
        where = where or ("player" if ext in MEDIA_EXTS else "library" if ext in BOOK_EXTS
                          else "images" if ext in IMAGE_EXTS else "")
        need = packs.pack_for(where or "convert")             # Phase 74: the pack this needs is chosen?
        if need and not self.need_pack(need):
            return
        if where in ("tags", "ebook"):                      # Phase 44: the two format tools (dialogs)
            self.open_files_batch([path], where)
            return
        if where == "edit":                                   # Phase 140: "Edit video…" is the simple way in, not the
            where = "quick"                                   #  Convert & batch form (seen on the owner's screen, 27 Dec)
        if where.startswith("quick") or where == "editor":   # Phase 93: Quick edit (with a purpose) / the Editor
            self.show_page("video")
            vp = self.page("video")
            if where == "editor":
                vp.open_in_editor([path])
                return
            vp.tabs.setCurrentWidget(vp.quick)
            purpose = where.partition(":")[2]
            if purpose:
                vp.quick.choose_purpose(purpose)
            vp.quick.add_files([path])
            return
        if where == "player":
            self.show_page("player")
            self.page("player").add([path])
        elif where == "library":
            self.show_page("library")
            self.page("library").open_path(path)
        elif where.startswith("pdf"):
            self.show_page("pdf")
            self.page("pdf").open_path(path, where.partition(":")[2] or "edit")
        elif where == "images:enhance":                     # Phase 113: straight into the photo enhancer
            self.show_page("images")
            if self.current_page() == "images":
                self.page("images").show_enhance(path)
        elif where == "images":
            self.show_page("images")
            self.page("images").add_files([path], select=True)
        else:
            self.open_converter_with([path])

    @Slot(object)
    def handle_add_request(self, req: dict):
        urls = req.get("urls") or ([req["url"]] if req.get("url") else [])
        if not urls:
            self.bring_to_front()
            return
        extra = {k: req.get(k, "") for k in ("referer", "cookies", "cookie_url", "filename", "user_agent")}
        if req.get("ask", True):                           # (Phase 134: and what the page's player loaded)
            self.open_add_dialog("\n".join(urls), {**extra, "urls": urls, "kind": req.get("kind"),
                                                    "streams": req.get("streams") or []})
        else:
            queue = req.get("queue") if self.m.queue_conf(req.get("queue") or "") else ""
            start = req.get("start", not queue)            # (in a named queue: the queue decides when)
            for u in urls:
                self.m.add(u, kind=req.get("kind") or None, referer=extra["referer"], cookies=extra["cookies"],
                           cookie_url=extra["cookie_url"] or urls[0], streams=list(req.get("streams") or []),
                           user_agent=extra["user_agent"], filename=extra["filename"] or None,
                           save_dir=req.get("folder") or None, queue=queue, start_now=bool(start))
            self.tray_message("Download added", extra["filename"] or urls[0], target="downloads")

    @Slot(object)
    def handle_take_request(self, req: dict):
        """Phase 142 – "Take exactly this": the one thing pointed at in the browser downloads at once. Asked for in Rangvo:
        Rangvo comes back to the front on that page. Asked for in the browser (or Shift: more to come): he stays there."""
        finder = self.page_widgets.get("search") if req.get("token") else None
        mine = finder is not None and finder.take(req, self.grabber)
        if not mine:
            self.grabber.take(req)
        if req.get("from_app") and not req.get("more"):
            self.bring_to_front()
            self.show_page("search" if mine else "grabber")
        else:
            self.tray_message("Downloading", req.get("name") or "What you pointed at",
                              target="search" if mine else "grabber")

    def _remove_selected(self):
        items = self.downloads.selected()
        if items:
            self.downloads._remove(items, False)

    def _toggle_queue(self):
        (self.m.stop_queue if self.m.queue_running else self.m.start_queue)()
        self._update_actions()

    def _limit_changed(self):
        self.m.set_speed_limit(self.limit_combo.currentData())
        config.save(self.s)

    def find_free_copy(self, words: str):
        """Phase 47: Library → a world book → Find a free copy: Find Files, e-books, these words."""
        self.show_page("search")
        fp = self.page("search")
        try:
            i = fp.kind.findData("ebooks")
            if i >= 0:
                fp.kind.setCurrentIndex(i)
            fp.search(words)
        except Exception:  # noqa: BLE001 - the page is there; the words just aren't filled in
            pass

    def apply_app_keys(self):
        """The main window's own shortcuts (Settings → Help & tips), made again when they change (Phase 63)."""
        from .. import app_keys as ak
        for sc in self._app_shortcuts:
            sc.setEnabled(False)
            sc.setParent(None)
            sc.deleteLater()
        made = []
        made += ak.bind(self, self.s, "app.add", lambda: self.open_add_dialog(), Qt.WindowShortcut)
        made += ak.bind(self, self.s, "app.settings", lambda: self.open_settings(), Qt.WindowShortcut)
        made += ak.bind(self, self.s, "app.global_search", self.find_anything, Qt.WindowShortcut)
        if getattr(self, "side_find", None) is not None:          # (the box shows the key as set)
            self.side_find.set_keys((ak.keys(self.s, "app.global_search") or [""])[0])
        made += ak.bind(self, self.s, "app.screen_text", self.open_screen_text, Qt.WindowShortcut)   # (Phase 75)
        made += ak.bind(self, self.s, "app.menu", lambda: self.set_menu_hidden(not self.s.menu_hidden),
                        Qt.WindowShortcut)                                                            # (Phase 138)
        self._show_keys()
        for key, action in self._page_actions().items():
            made += ak.bind(self, self.s, action, lambda k=key: self.show_page(k), Qt.WindowShortcut)
        self._app_shortcuts = made

    def open_settings(self, section: str = "", anchor: str = ""):
        dlg = SettingsDialog(self.s, self)
        if section:                                     # (Phase 63: e.g. a tool's "Help & tips" button)
            dlg.show_section(section, anchor)
        if dlg.exec():
            new = dlg.result_settings()
            old_port = (self.s.server_port, self.s.http_api, self.s.api_enabled)
            if new.start_with_windows != self.s.start_with_windows:
                from .. import system
                system.set_autostart(new.start_with_windows)
            skin_changed = new.skin != self.s.skin
            remote_changed = (new.remote_enabled, new.remote_port, new.remote_pin, new.lan_allow_public,
                              list(new.lan_trusted)) != \
                (self.s.remote_enabled, self.s.remote_port, self.s.remote_pin, self.s.lan_allow_public,
                 list(self.s.lan_trusted))
            dlna_changed = (new.dlna_server, new.dlna_folder, new.dlna_port, new.download_dir,
                            new.lan_allow_public) != \
                (self.s.dlna_server, self.s.dlna_folder, self.s.dlna_port, self.s.download_dir,
                 self.s.lan_allow_public)
            folder_changed = os.path.normcase(os.path.abspath(new.download_dir or "")) != \
                os.path.normcase(os.path.abspath(self.s.download_dir or ""))
            for f in dataclasses.fields(new):
                setattr(self.s, f.name, getattr(new, f.name))
            if folder_changed:                          # (2.45.1: a renamed / moved folder – its files found again)
                self.relocate_downloads([self.s.download_dir])
            self.m.set_speed_limit(self.s.speed_limit_kbps)
            config.save(self.s)
            if "player" in self.page_widgets:
                self.page_widgets["player"].apply_settings()
            self.apply_app_keys()
            self.apply_packs()                              # Phase 74: packs ticked / unticked
            self.apply_hotkey()                             # Phase 75
            idx = self.limit_combo.findData(self.s.speed_limit_kbps)
            if idx >= 0:
                self.limit_combo.blockSignals(True)
                self.limit_combo.setCurrentIndex(idx)
                self.limit_combo.blockSignals(False)
            if remote_changed:
                self.apply_remote(restart=True)
            if dlna_changed:
                self.apply_dlna(restart=True)
            if skin_changed:
                self.change_skin(self.s.skin)
            if (self.s.server_port, self.s.http_api, self.s.api_enabled) != old_port:
                QMessageBox.information(self, "Settings", "Restart the app to apply the local HTTP port / automation "
                                                          "API setting.")
            self.statusBar().showMessage("Settings saved", 3000)

    def change_skin(self, skin: str) -> float:
        """Phase 95 (the owner: "after changing the skin the app goes silent – it looks frozen – and needs a
        restart"): a line says it is changing, the pointer shows it is busy, and every page – also the ones made
        before – takes the new colours, icons and title bar at once. Returns the seconds it took."""
        import time as _t
        app = QApplication.instance()
        t0 = _t.perf_counter()
        self.finish_half_pages()
        self.statusBar().showMessage(f"Changing the skin to {skin}…")
        app.setOverrideCursor(Qt.WaitCursor)
        try:
            app.processEvents()
            theme.apply(app, skin)
            for w in app.topLevelWidgets():
                w.update()
        finally:
            app.restoreOverrideCursor()
        took = _t.perf_counter() - t0
        self.statusBar().showMessage(f"Skin changed to {skin}.", 4000)
        return took

    def apply_remote(self, restart: bool = False):
        from ..remote import RemoteServer
        if self.remote and (restart or not self.s.remote_enabled):
            self.remote.stop()
            self.remote.revoke_all()
            self.remote = None
        if self.s.remote_enabled and not self.remote:
            def start():
                if self.remote or not self.s.remote_enabled:
                    return
                self.remote = RemoteServer(self.m, self.s, player=lambda: self.page_widgets.get("player"))
                from .bridge import init_ui_relay, ui
                init_ui_relay()
                self.remote.on_pair = lambda req: ui(lambda: self.ask_pair(req))     # (Phase 92: "Ask the PC")
                if not self.remote.start():
                    self.remote = None
                    self.statusBar().showMessage(f"Remote control: port {self.s.remote_port} is busy", 10000)
                    return
                from .. import lan_check, remote as _rm              # (Phase 95: the Wi-Fi adapter's address,
                from .bridge import run_in_thread                     #  not a VPN's or a virtual one's)
                run_in_thread(lambda: lan_check.best_address(lan_check.addresses(), lan_check.profiles()),
                              lambda ip: setattr(_rm, "PREFERRED_IP", ip or _rm.PREFERRED_IP), lambda _e: None)
            self._when_home_network("Phone remote", start)

    def ask_pair(self, req: dict) -> None:
        """Phase 92: a phone on the Wi-Fi asks to be let in – Allow / Don't allow, with the code it shows (so you
        know it is your phone asking). Unanswered, it goes away after 2 minutes; nothing is let in without a yes."""
        from ..remote import ASK_SECONDS
        rs = self.remote
        if rs is None:
            return
        code = f"{req['code'][:3]} {req['code'][3:]}"
        box = QMessageBox(self)
        box.setWindowTitle(f"{APP_NAME} – phone remote")
        box.setIcon(QMessageBox.Question)
        box.setText(f"<b>{html.escape(req['name'])}</b> ({html.escape(req['ip'])}) wants to control "
                    f"{APP_NAME}.")
        box.setInformativeText(f"Its screen shows the code <b style='font-size:15pt'>{code}</b>.<br>Allow it only "
                               "if that is your phone and the code is the same.")
        allow = box.addButton("Allow", QMessageBox.AcceptRole)
        allow.setObjectName("primary")
        allow.style().unpolish(allow)
        allow.style().polish(allow)
        deny = box.addButton("Don't allow", QMessageBox.RejectRole)
        box.setDefaultButton(deny)                         # (Enter or Esc never lets a phone in)
        box.setEscapeButton(deny)
        box.setModal(False)
        box.setAttribute(Qt.WA_DeleteOnClose)

        def answered(_b=None):
            rs.answer_pair(req["id"], box.clickedButton() is allow)
        box.finished.connect(answered)

        def too_late():
            try:
                if box.isVisible():
                    box.close()
            except RuntimeError:                           # (answered and gone already)
                pass
        QTimer.singleShot(ASK_SECONDS * 1000, too_late)
        self.pair_box = box
        if not self.isVisible() and getattr(self, "tray", None) is not None:
            self.tray_message(APP_NAME, f"{req['name']} wants to control {APP_NAME} – open the app to allow it.")
        box.show()
        box.raise_()

    def _when_home_network(self, what: str, start) -> None:
        """Phase 26: the phone remote and the DLNA server open a port to the whole network, so they only start on
        a network Windows calls "Private" (home) – not on café, hotel or college Wi-Fi ("Public") – unless
        Settings → Remote allows public networks too. Checked in the background (it takes about a second)."""
        if self.s.lan_allow_public:
            start()
            return
        from .. import system
        from .bridge import run_in_thread

        def done(public):
            trusted = set(getattr(self.s, "lan_trusted", []) or [])
            public = [n for n in public if n not in trusted]          # (Phase 95: "This is my home network")
            if public:
                names = ", ".join(public[:2])
                log.warning("%s not started: public network %s", what, names)
                # Phase 95 (the owner: "still the site can't be reached"): his network was "Public" and the only
                # sign was this status line for 30 s – now a bar that stays, with the fix one click away
                self.next_bar.notice(f"{what} is off: Windows calls this network (“{names}”) Public.",
                                     "Check the remote", lambda: self.open_settings("Remote"))
            else:
                start()
        run_in_thread(system.public_networks, done, lambda _e: start())

    def apply_dlna(self, restart: bool = False):
        if self.dlna and (restart or not self.s.dlna_server):
            self.dlna.stop()
            self.dlna = None
        if self.s.dlna_server and not self.dlna:
            import uuid
            from ..dlna import MediaServer
            if not self.s.dlna_uuid:
                self.s.dlna_uuid = str(uuid.uuid4())
                config.save(self.s)
            folder = self.s.dlna_folder or self.s.download_dir
            os.makedirs(folder, exist_ok=True)

            def start():
                if self.dlna or not self.s.dlna_server:
                    return
                self.dlna = MediaServer(folder, self.s.dlna_port, udn=self.s.dlna_uuid)
                if not self.dlna.start():
                    self.dlna = None
                    self.statusBar().showMessage(f"Media server (DLNA): port {self.s.dlna_port} is busy", 10000)
            self._when_home_network("Media server (DLNA)", start)

    def _about(self):
        """Phase 37: the licence of the app (AGPL-3.0) and of what it is built with, with the notices and the source
        code one click away (the GPL / AGPL want both handed over with every copy). 106.1 (the owner): no "formerly
        …" line; the technical details (yt-dlp, FFmpeg, the graphics card) folded under "System details" with a Copy
        button; Licences / Source code / Privacy on the left, OK – the one main button – on the right."""
        from ..converter import available_gpu_encoders, gpu_summary
        from ..engine.media_engine import ytdlp_version
        from ..tools import app_root, ffmpeg_exe
        import platform as _pf
        details = (f"{APP_NAME} {RELEASE} · build {__version__}\n"
                   f"Windows: {_pf.platform()}\nPython {_pf.python_version()}\n"
                   f"yt-dlp {ytdlp_version()}\nFFmpeg: {ffmpeg_exe() or 'not found'}\n"
                   f"Graphics card for video: {gpu_summary()}"
                   f"{'' if self.s.use_gpu or not available_gpu_encoders() else ' (switched off in Settings)'}")
        text = (f"<h3>{APP_NAME} {RELEASE}</h3>"
                f"<small>build {__version__}</small><br><br>"
                "Downloads · link grabber · torrents · video editor · video &amp; image tools · "
                "player · PDF tools · library &amp; reader<br>"
                "<b>Works offline – your files never leave this PC.</b><br><br>"        # (Phase 93)
                f"{COPYRIGHT} · <a href='{HOME_PAGE}'>github.com/rangvo/rangvo</a><br><br>"   # (7 Dec 2026)
                "<small><b>Free software</b> under the GNU Affero General Public License v3 (AGPL-3.0): you may "
                "use, copy, change and share it – also changed copies, as long as they stay under the same "
                "licence with their source code. No warranty.<br>"
                "Built with PySide6 / Qt (LGPL-3.0), PyMuPDF (AGPL-3.0), yt-dlp (Unlicense), libtorrent, "
                "Pillow, OpenCV and other free libraries; FFmpeg and mpv (GPL) and gallery-dl (GPL-2.0, run as a "
                "separate program) come with it as programs of their own. "
                "<b>Licences…</b> shows every notice, <b>Source code…</b> where the source is, "
                "<b>Privacy…</b> what stays on this PC and what connects.</small>")
        box = _AboutBox(self, text, details, self.windowIcon().pixmap(64, 64))
        lic, src, priv = box.lic, box.src, box.priv
        self._about_box = box                            # (tests look at it)
        box.exec()
        root = app_root()
        if box.clickedButton() is priv:
            from .. import system
            for cand in (root / "PRIVACY.md", root / "source" / "PRIVACY.md"):
                if cand.exists():
                    system.open_path(str(cand))
                    break
        elif box.clickedButton() is lic:
            from .. import system
            for cand in (root / "licenses" / "THIRD-PARTY-NOTICES.txt", root / "LICENSE.txt", root / "LICENSE"):
                if cand.exists():
                    system.open_path(str(cand))
                    break
        elif box.clickedButton() is src:
            from .. import system
            folder = root / "source"
            if folder.is_dir():
                system.open_path(str(folder))
            else:                                       # (run from source: this folder is the source)
                system.open_path(str(root))

    # ---------------------------------------------------------------- 2.45.1: renamed / moved download folders
    def relocate_downloads(self, roots: list[str], tell: bool = False):
        """Finished downloads shown as "File deleted" because their folder was renamed or moved: look for them in
        `roots` (a worker thread) and point the list at where they are now. Nothing on disk is changed."""
        from .bridge import run_in_thread
        if not self.m.missing_files():
            if tell:
                QMessageBox.information(self, "Find moved files", "Every finished download's file is where the list "
                                                                  "says – nothing to find.")
            return

        def done(r):
            found, left = r
            if found:
                self.statusBar().showMessage(f"Found {found} moved download(s) again" +
                                             (f" – {left} still missing" if left else ""), 15000)
                self.downloads.refresh_files()
            if tell:
                where = "\n".join(roots)
                if found:
                    QMessageBox.information(self, "Find moved files", f"Found {found} file(s) in\n{where}\n\nThe "
                                            "list now points to them." + (f"\n\n{left} still not found – use "
                                            "Find moved files… again with the folder they are in, or right-click "
                                            "one → Find the file…" if left else ""))
                else:
                    QMessageBox.information(self, "Find moved files", f"None of the {left} missing file(s) is in\n"
                                            f"{where}\n\nChoose the folder they are in now (it may be a folder "
                                            "above it).")
        run_in_thread(lambda: self.m.relocate_missing(roots), done,
                      lambda e: self.statusBar().showMessage(f"Couldn't look for moved files: {e}", 10000))

    def _file_renamed(self, old: str, new: str) -> None:
        """Phase 139: a download renamed in the list – a book keeps its place on the shelf."""
        lib = self.library()
        b = lib.by_path(old)
        if b is not None:
            b.path = os.path.abspath(new)
            lib.update(b)

    def find_moved_files(self):
        """Downloads → More → Find moved files…: the folder they are in now."""
        from PySide6.QtWidgets import QFileDialog
        if not self.m.missing_files():
            QMessageBox.information(self, "Find moved files", "Every finished download's file is where the list says "
                                                              "– nothing to find.")
            return
        d = QFileDialog.getExistingDirectory(self, "Where are the downloaded files now?", self.s.download_dir)
        if d:
            self.relocate_downloads([d], tell=True)

    def offer_recovery(self, tries: int = 0):
        """Phase 82: PDFs with unsaved changes copied before the app or the PC stopped – offered back: Restore
        (opened in PDF Tools → Edit text & pictures, unsaved), Not now (asked again next start) or Discard."""
        import time as _t
        from .. import recovery
        items = recovery.pending()
        if not items:
            return None
        if QApplication.activeModalWidget() is not None and tries < 20:      # (another question is open: after it)
            QTimer.singleShot(1500, lambda: self.offer_recovery(tries + 1))
            return None

        def ago(m):
            mins = max(0, int((_t.time() - float(m.get("saved_at", 0))) // 60))
            return ("just now" if mins < 1 else f"{mins} min ago" if mins < 60 else
                    f"{mins // 60} h ago" if mins < 48 * 60 else f"{mins // 1440} days ago")
        rows = "".join(
            f"<li><b>{html.escape(m.get('name', ''))}</b> – {recovery.TOOL_NAMES.get(m.get('tool'), 'PDF Tools')}, "
            f"copied {ago(m)}" + (" <i>(the file was changed after that)</i>" if recovery.changed_since(m) else "")
            + "</li>" for m in items)
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Information)
        n = len(items)
        box.setText(f"{APP_NAME} stopped before {'this PDF was' if n == 1 else f'these {n} PDFs were'} saved – "
                    "the changes were kept.")
        box.setInformativeText(f"<ul>{rows}</ul>Restore opens {'it' if n == 1 else 'them'} in PDF Tools → Edit "
                               "text &amp; pictures, not saved yet: Save puts the changes in the file, Save as… "
                               "makes a copy.")
        restore = box.addButton("Restore", QMessageBox.AcceptRole)
        restore.setObjectName("primary")                                   # (the main choice)
        box.addButton("Not now", QMessageBox.RejectRole)
        drop = box.addButton("Discard…", QMessageBox.DestructiveRole)
        box.setDefaultButton(restore)
        box.setStyleSheet("QLabel#qt_msgbox_label, QLabel#qt_msgbox_informativelabel { min-width: 440px; }")
        box.exec()
        if box.clickedButton() is restore:
            self.show_page("pdf")
            return self.page("pdf").restore(items)
        if box.clickedButton() is drop:
            if QMessageBox.question(self, APP_NAME, "Throw these unsaved changes away for good?",
                                    QMessageBox.Discard | QMessageBox.Cancel) == QMessageBox.Discard:
                for m in items:
                    recovery.remove(m["key"])
        return None

    def last_run_notice(self, report):
        """Phase 77: the last run crashed (a message, with the report's folder) or only didn't close normally (a
        line in the status bar – a shut-down PC is no news). The report stays on this PC."""
        if not crash.was_crash(report):
            self.statusBar().showMessage(f"{APP_NAME} didn't close normally last time – a note was kept "
                                         "(Settings → Updates & health → Crash reports)", 15000)
            return None
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Warning)
        box.setText(f"{APP_NAME} crashed last time.")
        box.setInformativeText("A report was written on this PC – nothing was sent anywhere. If it keeps "
                               "happening, Settings → Updates & health → “Make a report for the developer…” packs "
                               "it with the log, for you to send if you want to.")
        folder = box.addButton("Open the folder", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Ok)
        self._last_run_box = box
        if QGuiApplication.platformName() in ("offscreen", "minimal"):   # (tests: don't block)
            return box
        box.exec()
        if box.clickedButton() is folder:
            from .. import system
            system.open_path(str(crash.crash_dir()))
        return box

    # ================================================================ events
    def _next_check_page(self):
        """Phase 134: opens the page of the next download that needs you, one at a time."""
        nxt = self.m.next_check()
        if nxt and nxt[1]:
            self._open_check_page(nxt[1])

    def _open_check_page(self, url: str):
        self.downloads._open_page(url)

    def _rebuild_downloads(self) -> None:
        """Phase 140: the first change shows at once, all others of the same moment together (500 links from the Link Grabber
        made the whole list, and counted every site, 500 times: over 20 seconds)."""
        if self._list_again is not None:
            self._list_again = True
            return
        self._list_again = False
        self.downloads.rebuild()

        def rest():
            again, self._list_again = self._list_again, None
            if again and isValid(self):
                self.downloads.rebuild()
        QTimer.singleShot(0, rest)

    @Slot(str, object)
    def _on_download_event(self, ev, item):
        if ev in ("needs_person", "started", "removed", "changed", "busy"):
            self._next_check_page()
        if ev in ("added", "removed", "reordered"):
            self._rebuild_downloads()
        elif ev in ("completed", "failed", "paused", "started", "changed", "needs_person") and self.downloads.model.filter_key != "all":
            self.downloads.rebuild()
        if ev == "completed" and item is not None:
            self._auto_library(item)
            lp = getattr(self, "page_widgets", {}).get("library")   # (asked for on a book's own page: it says "Read now" there)
            there = lp is not None and lp.world_details.free.busy_with(item.id)
            if not item.error and item.path and getattr(self.s, "next_steps", True) and not there:
                self.next_bar.offer(item.path)                  # (Phase 93: what people usually do next)
            if item.error:
                self.tray_message("Completed with a warning", f"{item.filename}\n{item.error}",
                                  QSystemTrayIcon.Warning, "downloads")
            elif self.s.notify_on_complete:
                self.tray_message("Download complete", item.filename, target="downloads")
        elif ev == "failed" and item is not None:
            from .. import explain                     # (Phase 83: why, in plain words)
            h = explain.explain(item.error, kind=item.kind)
            self.tray_message(f"Download failed – {h.title}" if h else "Download failed",
                              f"{item.filename or item.url}\n{h.text if h else item.error}"[:300],
                              QSystemTrayIcon.Warning, "downloads")
        elif ev == "needs_person" and item is not None:         # (Phase 134: a check or a countdown – not a failure)
            from ..utils import host_of
            self.tray_message(f"Your turn – {host_of(item.page_url or item.url)}",
                              "The website wants to see a person. Pass the check on its page and start the download there "
                              "– Rangvo does the rest.", target="downloads")
        elif ev == "already_here" and item is not None:         # (Phase 134: the same video by another link)
            self.tray_message("You already have this video", item.filename or item.url, target="downloads")
        elif ev == "queue_done" and self.s.notify_on_complete:
            said = self.m.run_summary()                          # (Phase 134: what really happened)
            if said:
                self.tray_message(*said, target="downloads")
        elif ev == "power_action":
            self._power_countdown()
        elif ev == "request_exit":
            self.quit_app()
        elif ev in ("queue", "schedule_start", "schedule_stop"):
            self._update_actions()
            self.downloads.refresh_queues()
        elif ev == "busy":
            self._update_actions()
            if self.m.busy:
                how = "slowed down" if self.s.busy_action == "slow" else "paused"
                self.statusBar().showMessage(f"Downloads {how}: {self.m.busy}", 8000)
            else:
                self.statusBar().showMessage("The PC is free again – downloads continue", 5000)

    def _power_countdown(self):
        """Phase 26: "shut down / sleep when done" can be cancelled from the app (not only with `shutdown /a`)."""
        what = "shut down" if self.s.scheduler.after_queue_done == "shutdown" else "go to sleep"
        box = QMessageBox(QMessageBox.Warning, "Downloads finished",
                          f"All downloads finished. The PC will {what} in {self.m.POWER_DELAY} seconds.",
                          QMessageBox.Cancel, self)
        box.setModal(False)
        box.button(QMessageBox.Cancel).setText(f"Don't {what}")
        box.buttonClicked.connect(lambda _b: (self.m.cancel_power_action(),
                                              self.statusBar().showMessage(f"Cancelled – the PC won't {what}", 8000)))
        QTimer.singleShot(self.m.POWER_DELAY * 1000, box.hide)      # (hide: closing would count as Cancel)
        self.bring_to_front()
        box.show()
        box.raise_()

    def _auto_library(self, item):
        if not self.s.add_downloads_to_library or not item.path:
            return
        ext = os.path.splitext(item.path)[1].lower()
        if item.category == "eBooks" or ext in (".pdf", ".epub", ".mobi", ".azw3", ".fb2", ".cbz", ".cbr", ".djvu",
                                                ".djv"):
            if ext == ".pdf" and getattr(self.s, "library_skip_small", True) and not book_like_pdf(item.path):
                log.info("not added to the Library (a short PDF or a web page saved as PDF): %s",
                         os.path.basename(item.path))
                return
            try:
                if self.library().add(item.path) and "library" in self.page_widgets:
                    self.page_widgets["library"].refresh_shelves()
            except Exception:  # noqa: BLE001
                log.exception("library add failed")

    def offer_next(self, path: str, how: str = "saved", skip=()) -> None:
        """30 Dec 2026: a part of Rangvo made this file – the bar under the page offers what people usually do next with it."""
        if path and getattr(self.s, "next_steps", True):
            self.next_bar.offer(path, how, skip)

    @Slot(str, object)
    def _on_convert_event(self, ev, job):
        if ev in ("added", "removed"):
            self.converter_tab.rebuild()
        if ev == "completed" and self.s.notify_on_complete:
            self.tray_message("Conversion finished", job.title, target="video")
        elif ev == "failed":
            from .. import explain
            h = explain.explain(job.error)
            self.tray_message(f"Conversion failed – {h.title}" if h else "Conversion failed",
                              f"{job.title}\n{h.text if h else job.error[-200:]}"[:300], QSystemTrayIcon.Warning,
                              "video")

    def tray_message(self, title, text, icon=QSystemTrayIcon.Information, target: str = ""):
        self._tray_target = target
        if self.tray.isVisible():
            self.tray.showMessage(title, text, icon, 5000)

    def _tick(self):
        page = self.current_page()
        lm = self.layouts
        if page == "downloads" or lm.is_detached("downloads"):
            self.downloads.tick()
        if page == "video" or lm.is_detached("video"):
            self.converter_tab.tick()
        speed = self.m.total_speed()
        n = self.m.active_count()
        self.speed_label.setText(f"⬇ {human_speed(speed) or '0 B/s'}")
        self.active_label.setText(f"{n} active")
        self._status_for_page(page, n)
        rule = self.m.active_speed_rule()
        self.rule_label.setText(f"⏱ scheduled limit {rule['kbps']} KB/s" if rule and rule.get("kbps") else "")
        if self.remote:
            self.rule_label.setText((self.rule_label.text() + "   " if self.rule_label.text() else "") + "📱 remote on")
        self.tray.setToolTip(f"{APP_NAME}\n{n} active · {human_speed(speed) or 'idle'}")
        self._update_actions()

    def eventFilter(self, obj, e):
        """Phase 106: typing while the side menu has the keyboard goes into Find anything (the menu's own jump to
        an item by its first letter did little – the arrow keys still move in it)."""
        nav = getattr(self, "nav", None)
        if nav is not None and obj is nav.viewport() and e.type() in (QEvent.MouseButtonRelease,
                                                                      QEvent.MouseButtonDblClick):
            QTimer.singleShot(0, self._sync_nav)
            QTimer.singleShot(0, self._forget_nav_hover)
            return False
        if obj is nav and e.type() == QEvent.KeyPress:
            text = e.text()
            if text and text.isprintable() and not text.isspace() and \
                    not (e.modifiers() & (Qt.ControlModifier | Qt.AltModifier)):
                self.find_anything(text)
                return True
        return super().eventFilter(obj, e)

    def _status_for_page(self, page: str, active: int) -> None:
        """Phase 106: the status bar follows the page on screen."""
        downloads = page in ("downloads", "grabber")
        for w in (self.limit_label, self.limit_combo, self.queue_label):
            w.setVisible(downloads)
        busy = active > 0
        self.speed_label.setVisible(downloads or busy)
        self.active_label.setVisible(downloads or busy)
        text = ""
        w = self.page_widgets.get(page)
        fn = getattr(w, "status_text", None)
        if callable(fn):
            try:
                text = fn() or ""
            except Exception:  # noqa: BLE001  (a page's line never breaks the window)
                log.debug("status_text failed", exc_info=True)
        if self.page_label.text() != text:
            self.page_label.setText(text)

    def _update_actions(self):
        if not hasattr(self, "a_resume"):
            return
        sel = self.downloads.selected()
        self.a_resume.setEnabled(any(i.status in ("paused", "failed", "queued") for i in sel))
        self.a_pause.setEnabled(any(i.status in ("downloading", "queued") for i in sel))
        self.a_remove.setEnabled(bool(sel))
        running = self.m.queue_running
        self.a_queue.setText("Stop queue" if running else "Start queue")
        sch = self.s.scheduler
        # Phase 99: "Idle" when the queue is on but nothing downloads or waits (not "Queue: running" over nothing)
        idle = running and not self.m.active_count() and not self._queued()
        text = ("Idle" if idle else "Queue: running" if running else
                (f"Queue: waiting for {sch.start_time}" if sch.enabled else "Queue: stopped"))
        if self.m.busy:
            text += f"  ·  {'slowed' if self.s.busy_action == 'slow' else 'held'}: {self.m.busy}"
        self.queue_label.setText(text)

    def _queued(self) -> bool:
        with self.m.lock:
            return any(i.status == "queued" for i in self.m.items.values())

    # ================================================================ clipboard
    def _clipboard_changed(self):
        if not self.s.clipboard_monitor:
            return
        text = QGuiApplication.clipboard().text() or ""
        if not text or text == self.ignore_next_clipboard:
            self.ignore_next_clipboard = ""
            return
        if self.isActiveWindow():
            return                                  # copying inside the app itself
        urls = [u for u in extract_urls(text, hashes=False)
                if looks_like_file_url(u) or detect_kind(u) != "http" or "doi.org/" in u or "arxiv.org/" in u]
        if not urls:
            return
        if self.s.clipboard_target == "dialog":
            self.open_add_dialog("\n".join(urls))
        else:
            n = self.grabber.add_links(links_from_text("\n".join(urls)))
            if n:
                self.tray_message("Link Grabber", f"{n} link(s) collected – open the Link Grabber to download.",
                                  target="grabber")

    def _paste_shortcut(self):
        focus = QApplication.focusWidget()
        if focus is not None and (focus.inherits("QLineEdit") or focus.inherits("QPlainTextEdit")
                                  or focus.inherits("QTextEdit")):
            focus.paste()
            return
        urls = extract_urls(QGuiApplication.clipboard().text() or "")
        if urls:
            self.open_add_dialog("\n".join(urls))

    # ================================================================ drag & drop
    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls() or md.hasText():
            e.acceptProposedAction()
            page = self._page_for_drop()
            if hasattr(page, "drag_over") and drops.files_in(md):
                page.drag_over(drops.files_in(md))

    def dragLeaveEvent(self, _e):
        page = self._page_for_drop()
        if hasattr(page, "drop_frame"):
            page.drop_frame.left()

    def _page_for_drop(self):
        """The open page, when it takes files itself (30 Dec 2026: the page you are on says what a file is for – the file's
        type decides only where no job is open)."""
        page = self.page_widgets.get(self.current_page())
        return page if hasattr(page, "take_drop") else None

    def _not_for_this_page(self, files: list, place: str) -> None:
        """Dropped on a page that can't use them: nothing opens by itself, the bar offers the way."""
        text, button = drops.other_words(files, place)

        def there():
            if place == "quick" and button == "Open in the Editor":
                self.page("video").to_editor(files)
            else:
                self.open_file_in_app(files[0])
        if not button or not self.next_bar.told(text, button, "open-in-new", there):
            self.statusBar().showMessage(text, 8000)

    def dropEvent(self, e):
        md = e.mimeData()
        page = self._page_for_drop()
        if page is not None and drops.files_in(md):         # (dropped beside the page: on the menu, the bar)
            page.take_drop(drops.files_in(md))
            return
        if self.current_page() == "grabber" and drops.files_in(md) and \
                all(drops.ext_of(f) in (".txt", ".csv", ".html", ".htm") for f in drops.files_in(md)):
            for f in drops.files_in(md):                    # (a list of links: the links in it)
                self.grabber.import_list(f)
            return
        if self.current_page() == "library" and drops.files_in(md) and \
                all(drops.ext_of(f) in BOOK_EXTS for f in drops.files_in(md)):
            books = drops.files_in(md)                      # (dropped on the shelf: it is a book, nobody is asked)
            self.open_file_in_app(books[0], "library") if len(books) == 1 else self.page("library").add_paths(books)
            return
        local = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []
        if local:
            torrents = [p for p in local if p.lower().endswith(".torrent")]
            if torrents:
                from pathlib import Path
                self.open_add_dialog("\n".join(Path(p).resolve().as_uri() for p in torrents))
                return
            # Phase 42: a dropped file goes to the same place the "act on this file" menu would send it –
            # a single file to its natural home (video plays, PDF/ebook opens, image edits), whatever page you
            # are on; several files grouped by type (and only a mixed bag falls back to the converter).
            if len(local) == 1:
                self.open_file_in_app(local[0])
                return
            exts = {os.path.splitext(p)[1].lower() for p in local}
            if exts <= BOOK_EXTS:
                self.show_page("library")
                self.page("library").add_paths(local)
            elif exts <= IMAGE_EXTS:
                self.show_page("images")
                self.page("images").add_files(local)
            elif exts <= MEDIA_EXTS:
                self.show_page("player")
                self.page("player").add(local)
            else:
                self.open_converter_with(local)
            return
        urls = extract_urls(md.text() or "\n".join(u.toString() for u in md.urls()))
        if urls:
            self.open_add_dialog("\n".join(urls))

    # ================================================================ window
    def bring_to_front(self):
        """Tray icon, a second start, the browser extension: show the window as it was (maximised stays
        maximised – showNormal() would shrink it)."""
        if self.isMinimized():
            self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    def showEvent(self, e):
        super().showEvent(e)
        lm = getattr(self, "layouts", None)
        if lm is not None:
            lm.main_shown()

    def closeEvent(self, e):
        if not self._quitting and self.s.minimize_to_tray and self.tray.isVisible():
            e.ignore()
            self.hide()
            if self.s.remember_layout:
                self.s.window_layout = self.layouts.save()
                config.save(self.s)
            if not getattr(self, "_told_tray", False):
                self._told_tray = True
                self.tray_message(APP_NAME, "Still running in the tray. Right-click the icon to exit.")
            return
        if not self.quit_app():
            e.ignore()
            return
        e.accept()

    def quit_app(self) -> bool:
        if self._quitting:
            return True
        if getattr(self, "idle", None) is not None:      # (Phase 92: no pages made while closing)
            self.idle.stop()
        self.finish_half_pages()                         # (Phase 140: whole, so each can close what it opened)
        lib = self.page_widgets.get("library")
        if lib is not None and not lib.close_reader():
            return False
        pdf = self.page_widgets.get("pdf")
        if pdf is not None and not pdf.shutdown():
            return False
        vid = self.page_widgets.get("video")
        if vid is not None and hasattr(vid, "shutdown") and not vid.shutdown():
            return False
        if _TAB:
            _TAB.close(self)
        pl = self.page_widgets.get("player")
        if pl is not None:
            pl.shutdown()
        self._quitting = True
        self.timer.stop()
        if self.remote:
            self.remote.stop()
        if self.dlna:
            self.dlna.stop()
        self.s.window_layout = self.layouts.save() if self.s.remember_layout else {}
        for w in self.layouts.windows.values():
            w.hide()
        config.save(self.s)
        self.tray.hide()
        if getattr(self, "_hotkey", None) is not None:
            self._hotkey.unregister()
        QApplication.instance().quit()
        return True


def tray_allowed() -> bool:
    """Phase 109.4: the tests set UDP_NO_TRAY – a test window never puts a Rangvo icon in the owner's tray or pops
    up its messages (a test process is ended without closing, so Windows kept its icon until the mouse passed over
    it, and the owner saw "Rangvo" in the tray while the app wasn't running)."""
    if os.environ.get("UDP_NO_TRAY"):
        return False
    return QSystemTrayIcon.isSystemTrayAvailable()


def QColor_muted():
    from PySide6.QtGui import QColor
    return QColor(theme.NAV_MUTED)          # the side bar's group headings (Phase 46: side-bar colours)


__all__ = ["MainWindow", "QWidget"]


SHORT_PDF_PAGES = 20          # Phase 107: a finished PDF download with fewer pages isn't put on the shelf


def book_like_pdf(path: str) -> bool:
    """Phase 107 (the owner: a 17-page court judgment and printed web pages sat on the Library's shelf): a PDF
    download goes on the shelf only when it has 20 pages or more and isn't a web page a browser printed. A PDF
    that can't be read is given the benefit of the doubt (the Library shows its own message)."""
    try:
        import pymupdf

        from ..web_print import is_web_print
        with pymupdf.open(path) as d:
            if d.needs_pass:
                return True
            return d.page_count >= SHORT_PDF_PAGES and not is_web_print(d)
    except Exception:  # noqa: BLE001
        return True


class _AboutBox(QDialog):
    """106.1: About – the text, "System details" folded (with Copy), Licences / Source code / Privacy left, OK right."""

    def __init__(self, parent, text: str, details: str, pix):
        super().__init__(parent)
        from PySide6.QtWidgets import QPlainTextEdit
        self.setWindowTitle(APP_NAME)
        self._text = text
        self._clicked = None
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(pix)
        icon.setAlignment(Qt.AlignTop)
        top.addWidget(icon)
        body = QLabel(text, wordWrap=True, textFormat=Qt.RichText)
        body.setOpenExternalLinks(True)                   # (7 Dec 2026: the project's page)
        body.setMinimumWidth(460)
        top.addWidget(body, 1)
        lay.addLayout(top)
        self.more = QToolButton(text="System details", checkable=True)
        self.more.setIcon(theme.icon("chevron-right"))
        self.more.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.info = QPlainTextEdit(details, readOnly=True)
        self.info.setMaximumHeight(120)
        self.info.hide()
        self.copy_b = QPushButton(theme.icon("content-copy"), "Copy system info")
        self.copy_b.hide()
        self.copy_b.clicked.connect(lambda: (QApplication.clipboard().setText(details),
                                             self.copy_b.setText("Copied")))

        def fold(on):
            self.info.setVisible(on)
            self.copy_b.setVisible(on)
            self.more.setIcon(theme.icon("chevron-down" if on else "chevron-right"))
            self.adjustSize()
        self.more.toggled.connect(fold)
        row = QHBoxLayout()
        row.addWidget(self.more)
        row.addStretch(1)
        row.addWidget(self.copy_b)
        lay.addLayout(row)
        lay.addWidget(self.info)
        btns = QHBoxLayout()
        self.lic = QPushButton("Licences…")
        self.src = QPushButton("Source code…")
        self.priv = QPushButton("Privacy…")
        self.ok = QPushButton("OK", objectName="primary")
        self.ok.setDefault(True)
        for b in (self.lic, self.src, self.priv):
            btns.addWidget(b)
            b.clicked.connect(lambda _c=False, b=b: self._pick(b))
        btns.addStretch(1)
        btns.addWidget(self.ok)
        self.ok.clicked.connect(lambda: self._pick(self.ok))
        lay.addLayout(btns)

    def _pick(self, b):
        self._clicked = b
        self.accept()

    def clickedButton(self):
        return self._clicked

    def text(self) -> str:
        return self._text

    def buttons(self) -> list:
        return [self.lic, self.src, self.priv, self.ok]
