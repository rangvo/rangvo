"""TV tab of the Player: IPTV channel lists (M3U playlists, Xtream Codes logins) with logos, groups,
search, favourites, recently watched and the TV guide (now / next)."""
from __future__ import annotations

import hashlib
import os
import queue
import threading
import time

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QRadioButton, QToolButton, QVBoxLayout, QWidget)

from .. import iptv, iptv_more
from ..config import Settings
from . import theme
from .bridge import run_in_thread, ui
from .tv_plans import PlansDialog, RecordDialog, TvPlanner

ALL, FAVS, RECENT = "__all__", "__favs__", "__recent__"
MAX_RECENT = 30
KINDS = (("television", "Channels", "live"), ("movie-open-outline", "Films", "film"), ("television-classic", "Series", "series"),
         ("radio", "Radio", "radio"))
MOST = 4000                                    # films shown at once (the search looks through all of them)
LANGUAGES = ("Bengali", "Hindi", "English")    # radio: asked for first
FREE_LIST_HINT = "https://iptv-org.github.io/iptv/countries/in.m3u"


def _client(settings: Settings):
    from ..engine.http_engine import build_client
    return build_client(settings, max_connections=6)


class SourceDialog(QDialog):
    """Add or change an IPTV source."""

    def __init__(self, src: dict | None = None, parent=None):
        super().__init__(parent)
        src = dict(src or {})
        self.setWindowTitle("TV source")
        self.setMinimumWidth(560)
        self.m3u = QRadioButton("M3U playlist (link or file)")
        self.xtream = QRadioButton("Xtream Codes login")
        grp = QButtonGroup(self)
        grp.addButton(self.m3u)
        grp.addButton(self.xtream)
        (self.xtream if src.get("kind") == "xtream" else self.m3u).setChecked(True)
        self.name = QLineEdit(src.get("name", ""), placeholderText="e.g. My TV")
        self.url = QLineEdit(src.get("url", ""))
        self.browse = QToolButton(icon=theme.icon("folder-outline"))
        self.browse.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        self.browse.clicked.connect(self._pick)
        urow = QHBoxLayout()
        urow.addWidget(self.url, 1)
        urow.addWidget(self.browse)
        self.user = QLineEdit(src.get("user", ""))
        self.password = QLineEdit(src.get("password", ""))
        self.password.setEchoMode(QLineEdit.Password)
        self.epg = QLineEdit(src.get("epg", ""), placeholderText="optional – taken from the playlist when empty")
        self.form = QFormLayout()
        self.form.addRow("", self.m3u)
        self.form.addRow("", self.xtream)
        self.form.addRow("Name", self.name)
        self.url_label = QLabel()
        self.form.addRow(self.url_label, urow)
        self.form.addRow("User name", self.user)
        self.form.addRow("Password", self.password)
        self.form.addRow("TV guide (XMLTV)", self.epg)
        self.hint = QLabel("", objectName="hint", wordWrap=True)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(self.form)
        lay.addWidget(self.hint)
        lay.addWidget(bb)
        self.m3u.toggled.connect(self._kind)
        self._kind()

    def _kind(self):
        x = self.xtream.isChecked()
        self.url_label.setText("Server" if x else "Playlist link or file")
        self.url.setPlaceholderText("http://provider.example:8080" if x else "https://…/playlist.m3u  or  C:\\…\\tv.m3u")
        self.browse.setVisible(not x)
        for w in (self.user, self.password):
            w.setEnabled(x)
            self.form.labelForField(w).setEnabled(x)
        self.hint.setText(
            "Use the server, user name and password your IPTV provider gave you." if x else
            "No channels come with the app. Use the M3U link from your IPTV provider, or a free public list – "
            f"for example free channels of one country from the iptv-org project: {FREE_LIST_HINT} "
            "(change 'in' to another country code).")

    def _pick(self):
        path, _ = QFileDialog.getOpenFileName(self, "Playlist file", "", "Playlists (*.m3u *.m3u8);;All files (*)")
        if path:
            self.url.setText(path)

    def _ok(self):
        if not self.url.text().strip():
            QMessageBox.information(self, "TV source", "Enter the playlist link or server.")
            return
        if self.xtream.isChecked() and not self.user.text().strip():
            QMessageBox.information(self, "TV source", "Enter the user name.")
            return
        self.accept()

    def result_source(self) -> dict:
        x = self.xtream.isChecked()
        url = self.url.text().strip()
        name = self.name.text().strip() or (iptv.xtream_base(url).split("//")[-1] if x else
                                            os.path.splitext(os.path.basename(url.split("?")[0]))[0] or "TV")
        return {"name": name, "kind": "xtream" if x else "m3u", "url": url,
                "user": self.user.text().strip() if x else "", "password": self.password.text() if x else "",
                "epg": self.epg.text().strip()}


class TvPanel(QWidget):
    play = Signal(object)                 # Channel picked
    reconnect = Signal(object)            # the same Channel again after its stream dropped
    play_film = Signal(object)            # Phase 145b: a film, an episode or something from the archive
    said = Signal(str)
    stop_requested = Signal()             # the playing channel's source was removed / changed

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.channels: list[iptv.Channel] = []
        self.guide: dict = {}
        self.shown: list[iptv.Channel] = []
        self.current: iptv.Channel | None = None
        self.playing_url = ""
        self.errors: list[str] = []
        self._gen = 0                           # ignores results of an older load
        self._logos: dict[str, QIcon] = {}
        self._logo_wait: set[str] = set()
        self._logo_queue: queue.Queue = queue.Queue()
        self._logo_threads: list[threading.Thread] = []
        self._closed = False
        self._retries = 0
        self._last_retry = 0.0
        # Phase 145b: films, series and radio beside the channels; the guide by the hour; reminders and recordings
        self._pool: dict[str, list[iptv.Channel]] = {"film": [], "series": [], "radio": []}
        self._asked: dict[str, tuple] = {}       # kind -> what was asked for last
        self._series: iptv.Channel | None = None
        self._eps: list[iptv.Channel] = []
        self._playing_eps: list[iptv.Channel] = []
        self._before: iptv.Channel | None = None
        self._last_live: iptv.Channel | None = None
        self._countries: list[tuple[str, str]] = []
        self._guide_win = None
        self.planner = TvPlanner(self)
        self.planner.said.connect(self.said)
        self.planner.watch.connect(self.watch)

        self.kind = QComboBox()
        for icon, words, k in KINDS:
            self.kind.addItem(theme.icon(icon), words, k)
        self.kind.setToolTip("What to show")
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.guide_b = QToolButton(icon=theme.icon("television-guide"))
        self.guide_b.setToolTip("TV guide (E)")
        self.guide_b.clicked.connect(self.show_guide)
        self.source = QComboBox()
        self.source.setToolTip("Which source to show")
        self.source.currentIndexChanged.connect(self._fill)
        add = QToolButton(icon=theme.icon("playlist-plus"))
        add.setToolTip("Add IPTV")
        add.clicked.connect(self.add_source)
        more = QToolButton(icon=theme.icon("dots-vertical"))
        more.setToolTip("Change, remove or refresh sources")
        mm = QMenu(self)
        mm.addAction(theme.icon("pencil-outline"), "Change this source…", self._edit_source)
        mm.addAction(theme.icon("delete-outline"), "Remove this source", self._remove_source)
        mm.addSeparator()
        mm.addAction(theme.icon("refresh"), "Refresh channels and TV guide now", lambda: self.reload(force=True))
        mm.addSeparator()
        mm.addAction(theme.icon("record-rec"), "Recordings and reminders…", self.show_plans)
        more.setMenu(mm)
        more.setPopupMode(QToolButton.InstantPopup)
        top = QHBoxLayout()
        top.addWidget(self.source, 1)
        top.addWidget(self.guide_b)
        top.addWidget(add)
        top.addWidget(more)
        self.group = QComboBox()
        self.group.currentIndexChanged.connect(self._group_changed)
        self.search = QLineEdit(placeholderText="Search channels…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self._search_timer.start())
        self._search_timer = QTimer(self, singleShot=True, interval=250)
        self._search_timer.timeout.connect(self._search_now)
        self.list = QListWidget()
        self.list.setIconSize(QSize(34, 34))
        self.list.setUniformItemSizes(True)
        self.list.itemActivated.connect(lambda it: self.play_row(self.list.row(it)))
        self.list.currentRowChanged.connect(self._show_info)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.verticalScrollBar().valueChanged.connect(lambda: self._logo_timer.start())
        self._logo_timer = QTimer(self, singleShot=True, interval=150)
        self._logo_timer.timeout.connect(self._load_visible_logos)
        self.info = QLabel("", objectName="hint", wordWrap=True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status = QLabel("", objectName="hint", wordWrap=True)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        kinds = QHBoxLayout()
        kinds.addWidget(self.kind)
        kinds.addWidget(self.group, 1)
        lay.addLayout(kinds)
        lay.addWidget(self.search)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.info)
        lay.addWidget(self.status)
        self._minute = QTimer(self, interval=60_000)
        self._minute.timeout.connect(self._tick)
        self._minute.start()
        self._last_load = 0.0
        self._fill_sources()
        if self.s.iptv_sources:
            QTimer.singleShot(0, self.reload)
        else:
            self._empty_hint()

    # ---------------------------------------------------------------- sources
    def _empty_hint(self):
        self.status.setText("No TV sources yet. Press ＋ to add the M3U link or the Xtream Codes login from your IPTV "
                            "provider, or a free public playlist. No channels come with the app.")

    def _fill_sources(self):
        self.source.blockSignals(True)
        cur = self.source.currentData()
        self.source.clear()
        self.source.addItem("All sources", ALL)
        for src in self.s.iptv_sources:
            self.source.addItem(theme.icon("television-classic"), src.get("name", "TV"), src.get("name"))
        i = self.source.findData(cur)
        self.source.setCurrentIndex(max(0, i))
        self.source.blockSignals(False)

    def _selected_source(self) -> dict | None:
        name = self.source.currentData()
        if name in (None, ALL):
            return self.s.iptv_sources[0] if len(self.s.iptv_sources) == 1 else None
        return next((x for x in self.s.iptv_sources if x.get("name") == name), None)

    def add_source(self):
        dlg = SourceDialog(None, self)
        if dlg.exec():
            src = dlg.result_source()
            names = {x.get("name") for x in self.s.iptv_sources}
            base, n = src["name"], 2
            while src["name"] in names:
                src["name"] = f"{base} ({n})"
                n += 1
            self.s.iptv_sources.append(src)
            self._save()
            self._fill_sources()
            self.source.setCurrentIndex(self.source.findData(src["name"]))
            self.reload(force=True)

    def _edit_source(self):
        src = self._selected_source()
        if not src:
            QMessageBox.information(self, "TV", "Pick a source in the list above first.")
            return
        dlg = SourceDialog(src, self)
        if dlg.exec():
            new = dlg.result_source()
            self._stop_if_from(src)
            iptv.forget_source(src)
            self.s.iptv_sources[self.s.iptv_sources.index(src)] = new
            self._save()
            self._fill_sources()
            self.source.setCurrentIndex(max(0, self.source.findData(new["name"])))
            self.reload(force=True)

    def _remove_source(self):
        src = self._selected_source()
        if not src:
            QMessageBox.information(self, "TV", "Pick a source in the list above first.")
            return
        if QMessageBox.question(self, "TV", f"Remove the source “{src.get('name')}”?") != QMessageBox.Yes:
            return
        self._stop_if_from(src)
        iptv.forget_source(src)
        self.s.iptv_sources.remove(src)
        self._save()
        self._fill_sources()
        self.reload()

    def _stop_if_from(self, src: dict):
        if self.current and self.current.source == src.get("name"):
            self.stop_requested.emit()
            self.stopped()

    def _save(self):
        from .. import config
        config.save(self.s)

    # ---------------------------------------------------------------- loading
    def reload(self, force: bool = False):
        self._gen += 1
        gen = self._gen
        sources = [dict(x) for x in self.s.iptv_sources]
        if not sources:
            self.channels, self.guide = [], {}
            self._fill()
            self._empty_hint()
            return
        self.status.setText("Loading channels…")
        settings = self.s

        def work():
            chans, errors, guides = [], [], []
            with _client(settings) as c:
                for src in sources:
                    try:
                        got, epg = iptv.load_source(c, src, force)
                        chans += got
                        if epg:
                            guides.append((epg, got))
                    except Exception as e:  # noqa: BLE001
                        errors.append(f"{src.get('name')}: {e}")
            return chans, errors, guides

        run_in_thread(work, lambda r: self._loaded(gen, r, force),
                      lambda e: gen == self._gen and self.status.setText(f"Couldn't load channels: {e}"))

    def _loaded(self, gen, res, force):
        if gen != self._gen:
            return
        self.channels, self.errors, guides = res
        self._last_load = time.time()
        if self._k() == "live":
            self._fill_groups()
            self._fill()
            self._status()
        if self._guide_win is not None:
            self._guide_win.fill()
        if guides:
            settings = self.s

            def work():
                guide = {}
                with _client(settings) as c:
                    for url, chans in guides:
                        try:
                            guide.update(iptv.load_guide(c, url, chans, force))
                        except Exception as e:  # noqa: BLE001
                            self.errors.append(f"TV guide: {e}")
                return guide
            run_in_thread(work, lambda g: gen == self._gen and self._guide_loaded(g),
                          lambda e: gen == self._gen and self.errors.append(f"TV guide: {e}"))

    def _guide_loaded(self, guide):
        self.guide = guide
        if self._k() == "live":
            self._refresh_texts()
            self._show_info(self.list.currentRow())
            self._status()
        if self._guide_win is not None:
            self._guide_win.fill()

    def _status(self):
        n = len(self.channels)
        parts = [f"{n:,} channels" + (f" · TV guide for {len(self.guide):,}" if self.guide else "")]
        if self.errors:
            parts.append("⚠ " + " · ".join(self.errors[-3:]))
        self.status.setText("   ".join(parts))

    def _tick(self):
        if self.s.iptv_sources and time.time() - self._last_load > iptv.REFRESH_HOURS * 3600:
            self.reload()                        # automatic refresh
        else:
            self._refresh_texts()

    # ---------------------------------------------------------------- list
    def _fill_groups(self):
        cur = self.group.currentData()
        self.group.blockSignals(True)
        self.group.clear()
        for icon, words, data in self.group_choices(self._k()):
            self.group.addItem(theme.icon(icon), words, data) if icon else self.group.addItem(words, data)
        self.group.setCurrentIndex(max(0, self.group.findData(cur)))
        self.group.blockSignals(False)

    def _filtered(self) -> list[iptv.Channel]:
        src, grp = self.source.currentData(), self.group.currentData()
        q, kind = self.search.text().strip().lower(), self._k()
        if kind == "series" and self._series is not None:                   # (the episodes of one series)
            back = iptv.Channel(name="‹ All series", url="", kind="back", group=self._series.name)
            return [back] + [c for c in self._eps if q in c.name.lower()]
        chans = self.channels if kind == "live" else self._pool[kind]
        if kind == "radio":
            if grp in (FAVS, RECENT):
                order = {k: i for i, k in enumerate(self.s.iptv_favorites if grp == FAVS else self.s.iptv_recent)}
                chans = sorted((c for c in iptv_more.radio_kept() if c.key in order), key=lambda c: order[c.key])
                return [c for c in chans if q in c.name.lower()] if q else chans
            return chans                                                    # (the search was the server's)
        if src not in (None, ALL):
            chans = [c for c in chans if c.source == src]
        if grp == FAVS:
            favs = set(self.s.iptv_favorites)
            chans = [c for c in chans if c.key in favs]
        elif grp == RECENT:
            order = {k: i for i, k in enumerate(self.s.iptv_recent)}
            chans = sorted((c for c in chans if c.key in order), key=lambda c: order[c.key])
        elif grp not in (None, ALL):
            chans = [c for c in chans if c.group == grp]
        if q:
            chans = [c for c in chans if q in c.name.lower() or q in c.group.lower()]
        return chans

    def _fill(self):
        self.shown = self._filtered()
        cut = len(self.shown) if self._k() in ("film", "series") else 0
        if cut > MOST:
            self.shown = self.shown[:MOST]
            self.status.setText(f"The first {MOST:,} of {cut:,} are shown – choose a group or search for the others")
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        favs = set(self.s.iptv_favorites)
        blank = theme.icon("television-classic", theme.MUTED)
        for c in self.shown:
            it = QListWidgetItem(self._logos.get(c.logo, blank), self._text(c, favs))
            it.setToolTip(f"{c.name}\n{c.group}")
            self.list.addItem(it)
        self.list.setUpdatesEnabled(True)
        self._mark_playing()
        self._logo_timer.start()

    def _text(self, c: iptv.Channel, favs=None) -> str:
        favs = set(self.s.iptv_favorites) if favs is None else favs
        star = "★ " if c.key in favs else ""
        if c.kind != "live":
            return f"{star}{c.name}" + (f"\n{c.group}" if c.group else "")
        cur, _n = iptv.now_next(self.guide, c) if self.guide else (None, None)
        return f"{star}{c.name}" + (f"\n{cur.title}" if cur else (f"\n{c.group}" if c.group else ""))

    def _refresh_texts(self):
        favs = set(self.s.iptv_favorites)
        for i, c in enumerate(self.shown):
            it = self.list.item(i)
            if it:
                it.setText(self._text(c, favs))

    def _show_info(self, row):
        if not (0 <= row < len(self.shown)):
            self.info.setText("")
            return
        c = self.shown[row]
        cur, nxt = iptv.now_next(self.guide, c) if self.guide else (None, None)
        lines = [f"<b>{_esc(c.name)}</b>" + (f" · {_esc(c.group)}" if c.group else "")]
        if cur:
            lines.append(f"Now {iptv.fmt_clock(cur.start)}–{iptv.fmt_clock(cur.stop)}: <b>{_esc(cur.title)}</b>")
            if cur.desc:
                lines.append(_esc(cur.desc[:220]) + ("…" if len(cur.desc) > 220 else ""))
        if c.catchup:
            lines.append(f"Catch-up, {c.catchup_days:g} day{'s' if c.catchup_days != 1 else ''} back: in the TV guide")
        if nxt:
            lines.append(f"Next {iptv.fmt_clock(nxt.start)}: {_esc(nxt.title)}")
        if not cur and not nxt and self.guide and c.kind == "live":
            lines.append("No TV guide for this channel")
        self.info.setText("<br>".join(lines))

    def _mark_playing(self):
        for i, c in enumerate(self.shown):
            it = self.list.item(i)
            f = it.font()
            f.setBold(c.url == self.playing_url)
            it.setFont(f)

    # ---------------------------------------------------------------- logos
    def _load_visible_logos(self):
        if not self.shown:
            return
        first = self.list.indexAt(self.list.viewport().rect().topLeft()).row()
        last = self.list.indexAt(self.list.viewport().rect().bottomLeft()).row()
        first = max(0, first)
        last = len(self.shown) - 1 if last < 0 else last
        for c in self.shown[first:min(len(self.shown), last + 8)]:
            u = c.logo
            if not u or u in self._logos or u in self._logo_wait or not u.lower().startswith(("http", "file")):
                continue
            if self._closed:
                return
            self._logo_wait.add(u)
            self._logo_queue.put(u)
            if len(self._logo_threads) < 4:      # a few daemon threads: never hold up closing the app
                t = threading.Thread(target=self._logo_worker, daemon=True)
                self._logo_threads.append(t)
                t.start()

    def _logo_worker(self):
        while not self._closed:
            try:
                u = self._logo_queue.get(timeout=30)
            except queue.Empty:
                break
            self._fetch_logo(u)
        try:
            self._logo_threads.remove(threading.current_thread())
        except ValueError:
            pass

    def _fetch_logo(self, url):
        if self._closed:
            return
        path = iptv.cache_dir() / "logos" / hashlib.sha1(url.encode()).hexdigest()[:20]
        try:
            if not path.exists():
                path.parent.mkdir(exist_ok=True)
                import httpx
                r = httpx.get(url, timeout=10, follow_redirects=True, headers={"User-Agent": self.s.user_agent})
                if r.status_code != 200 or len(r.content) > 2_000_000:
                    return
                path.write_bytes(r.content)
            data = path.read_bytes()
        except Exception:  # noqa: BLE001
            return
        if not self._closed:
            ui(lambda: self._logo_ready(url, data))

    def _logo_ready(self, url, data):
        pm = QPixmap()
        if not pm.loadFromData(data) or pm.isNull():
            return
        icon = QIcon(pm.scaled(68, 68, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self._logos[url] = icon
        for i, c in enumerate(self.shown):
            if c.logo == url and self.list.item(i):
                self.list.item(i).setIcon(icon)

    # ---------------------------------------------------------------- playing
    def play_row(self, row: int):
        if not 0 <= row < len(self.shown):
            return
        c = self.shown[row]
        if c.kind == "back":
            self._series, self._eps = None, []
            self._fill()
        elif c.kind == "series":
            self._open_series(c)
        elif c.kind in ("film", "episode"):
            self._playing_eps = list(self._eps) if c.kind == "episode" else []
            self.play_film.emit(c)
        else:
            self.play_channel(c)

    def play_channel(self, c: iptv.Channel):
        if self._last_live is not None and self._last_live.key != c.key:
            self._before = self._last_live
        self._last_live = c
        if c.kind == "radio":
            iptv_more.keep_radio(c)
        self.current, self.playing_url, self._retries = c, c.url, 0
        self.s.iptv_recent = ([c.key] + [k for k in self.s.iptv_recent if k != c.key])[:MAX_RECENT]
        self._mark_playing()
        self.play.emit(c)

    def playing_channel(self) -> iptv.Channel | None:
        return self.current if self.current and self.playing_url else None

    def stopped(self):
        """The Player switched to something that isn't a TV channel."""
        self.playing_url = ""
        self.current = None
        self._mark_playing()

    def step(self, d: int):
        """Channel up / down within the list as it is shown."""
        if any(c.kind not in ("live", "radio") for c in self.shown):          # (films are in the list: through the channels)
            chans = self.live_channels()
            i = next((i for i, c in enumerate(chans) if c.url == self.playing_url), -1)
            if chans:
                self.play_channel(chans[(i + d) % len(chans)])
            return
        if not self.shown:
            return
        idx = next((i for i, c in enumerate(self.shown) if c.url == self.playing_url), -1)
        row = (idx + d) % len(self.shown) if idx >= 0 else (0 if d > 0 else len(self.shown) - 1)
        self.list.setCurrentRow(row)
        self.play_row(row)

    def retry(self) -> bool:
        """The stream dropped: try again (3 times in a row) – live streams hiccup."""
        if not self.current or not self.playing_url:
            return False                         # stopped meanwhile
        if time.time() - self._last_retry > 300:
            self._retries = 0                    # the last drop was long ago: a fresh set of tries
        if self._retries >= 3:
            return False
        self._retries += 1
        self._last_retry = time.time()
        self.reconnect.emit(self.current)
        return True

    def now_text(self, c: iptv.Channel) -> str:
        cur, _n = iptv.now_next(self.guide, c) if self.guide else (None, None)
        return f"{c.name} – {cur.title}" if cur else c.name

    # ---------------------------------------------------------------- menu
    def _menu(self, pos):
        row = self.list.indexAt(pos).row()
        if not (0 <= row < len(self.shown)):
            return
        c = self.shown[row]
        if c.kind == "back":
            return
        fav = c.key in self.s.iptv_favorites
        m = QMenu(self)
        m.addAction(theme.icon("play"), "Listen" if c.kind == "radio" else "Open" if c.kind == "series" else "Watch",
                    lambda: self.play_row(row))
        if c.kind in ("live", "radio"):
            rm = m.addMenu(theme.icon("record-rec"), "Record")
            for n in (30, 60, 120, 180):
                rm.addAction(f"From now, {n} minutes" if n < 60 else f"From now, {n // 60} hour{'s' if n > 60 else ''}",
                             lambda n=n: self.planner.record(c, "", time.time(), time.time() + n * 60 - 180))
            rm.addAction("At a time…", lambda: self._record_at(c))
        if c.kind == "series":
            m.exec(self.list.viewport().mapToGlobal(pos))
            return
        m.addAction(theme.icon("star-outline" if fav else "star"), "Remove from favourites" if fav else
                    "Add to favourites", lambda: self.toggle_favorite(c))
        m.addAction(theme.icon("content-copy"), "Copy stream link",
                    lambda: QGuiApplication.clipboard().setText(c.url))
        m.exec(self.list.viewport().mapToGlobal(pos))

    def toggle_favorite(self, c: iptv.Channel):
        if c.key in self.s.iptv_favorites:
            self.s.iptv_favorites.remove(c.key)
        else:
            self.s.iptv_favorites.append(c.key)
            if c.kind == "radio":
                iptv_more.keep_radio(c)
        self._save()
        if self.group.currentData() == FAVS:
            self._fill()
        else:
            self._refresh_texts()

    # ---------------------------------------------------------------- Phase 145b: films, series, radio
    def _k(self) -> str:
        return self.kind.currentData()

    def group_choices(self, kind: str = "live") -> list[tuple[str, str, str]]:
        """[(icon, words, data)] for the group list – also for the guide."""
        first = [("star", "Favourites", FAVS), ("history", "Recently listened" if kind == "radio" else "Recently watched", RECENT)]
        if kind == "radio":
            return [("radio", "Most heard", ALL)] + first + [("", f"In {x}", f"lang:{x.lower()}") for x in LANGUAGES] + \
                [("", n, f"land:{c}") for n, c in self._countries]
        names = {"live": ("television", "All channels"), "film": ("movie-open-outline", "All films"),
                 "series": ("television-classic", "All series")}[kind]
        pool = self.channels if kind == "live" else self._pool[kind]
        return [(*names, ALL)] + (first if kind == "live" else first[:1]) + \
            [("", g, g) for g in sorted({c.group for c in pool if c.group}, key=str.lower)]

    def live_channels(self, group: str | None = None) -> list[iptv.Channel]:
        """The channels of a group, whatever the list shows now."""
        src = self.source.currentData()
        chans = [c for c in self.channels if src in (None, ALL) or c.source == src]
        if group == FAVS:
            favs = set(self.s.iptv_favorites)
            return [c for c in chans if c.key in favs]
        if group == RECENT:
            order = {k: i for i, k in enumerate(self.s.iptv_recent)}
            return sorted((c for c in chans if c.key in order), key=lambda c: order[c.key])
        return [c for c in chans if group in (None, ALL) or c.group == group]

    def find(self, key: str) -> iptv.Channel | None:
        return next((c for c in self.channels if c.key == key), None) or next((c for c in iptv_more.radio_kept() if c.key == key), None)

    def _kind_changed(self, *_a) -> None:
        self._series, self._eps = None, []
        self.source.setEnabled(self._k() != "radio")
        self.search.setPlaceholderText({"live": "Search channels…", "film": "Search films…", "series": "Search series…",
                                        "radio": "Search stations all over the world…"}[self._k()])
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._fill_groups()
        self.group.blockSignals(True)
        self.group.setCurrentIndex(0)
        self.group.blockSignals(False)
        self._fill()
        self.info.setText("")
        self._status() if self._k() == "live" and self.s.iptv_sources else self._ask_for()
        if self._k() == "live" and not self.s.iptv_sources:
            self._empty_hint()

    def _group_changed(self, *_a) -> None:
        self._fill()
        if self._k() == "radio":
            self._ask_for()

    def _search_now(self) -> None:
        self._fill()
        if self._k() == "radio":
            self._ask_for()

    def _ask_for(self) -> None:
        """Get what the list shows now, unless it is here."""
        kind, settings = self._k(), self.s
        if kind == "radio":
            grp, words = str(self.group.currentData() or ALL), self.search.text().strip()
            if grp in (FAVS, RECENT):
                self.status.setText("")
                return
            want = (grp, words)
        elif kind in ("film", "series"):
            srcs = [dict(x) for x in settings.iptv_sources if x.get("kind") == "xtream"]
            if not srcs:
                self.status.setText("Films and series come with an Xtream Codes login. Press ＋ to add yours – playlists have only channels.")
                return
            want = tuple(iptv.source_id(x) for x in srcs)
        else:
            return
        if self._asked.get(kind) == want:
            return
        self._asked[kind] = want
        self.status.setText("Loading…")

        def work():
            errors: list[str] = []
            with _client(settings) as c:
                if kind == "radio":
                    lands = self._countries or iptv_more.radio_countries(c)
                    grp, words = want
                    return iptv_more.radio(c, words, grp[5:] if grp.startswith("land:") else "",
                                           grp[5:] if grp.startswith("lang:") else ""), errors, lands
                got = []
                for src in srcs:
                    try:
                        got += iptv_more.films(c, src, kind)
                    except Exception as e:  # noqa: BLE001
                        errors.append(f"{src.get('name')}: {e}")
                return got, errors, []

        def there(res):
            got, errors, lands = res
            if self._closed or self._asked.get(kind) != want:
                return
            self._pool[kind] = got
            fresh = bool(lands) and not self._countries
            self._countries = self._countries or lands
            if errors and not got:
                self._asked.pop(kind, None)                                  # (asked again the next time)
            if self._k() != kind:
                return
            if kind != "radio" or fresh:
                self._fill_groups()
            self.status.setText(f"{len(got):,} " + {"film": "films", "series": "series", "radio": "stations · free list: radio-browser.info"}[kind] +
                                ("   ⚠ " + " · ".join(errors[-3:]) if errors else ""))
            self._fill()

        def failed(e):
            self._asked.pop(kind, None)
            if self._k() == kind:
                self.status.setText(str(e))
        run_in_thread(work, there, failed)

    def _open_series(self, c: iptv.Channel) -> None:
        src = next((dict(x) for x in self.s.iptv_sources if x.get("name") == c.source), None)
        if src is None:
            return
        self.status.setText("Loading the episodes…")
        settings = self.s

        def work():
            with _client(settings) as cl:
                return iptv_more.episodes(cl, src, c)

        def there(eps):
            if self._closed or self._k() != "series":
                return
            self._series, self._eps = c, eps
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self._fill()
            self.status.setText(f"{c.name}: {len(eps)} episodes")
        run_in_thread(work, there, lambda e: self.status.setText(str(e)))

    def next_episode(self, c: iptv.Channel) -> iptv.Channel | None:
        i = next((i for i, x in enumerate(self._playing_eps) if x.num == c.num), -1)
        return self._playing_eps[i + 1] if 0 <= i < len(self._playing_eps) - 1 else None

    def by_memory(self, key: str, name: str) -> iptv.Channel | None:
        """A provider's film the Player remembered: "rangvo-tv://source/film/12.mkv"."""
        from urllib.parse import unquote
        parts = key.partition("://")[2].split("/")
        src = next((x for x in self.s.iptv_sources if x.get("kind") == "xtream" and
                    x.get("name", "").casefold() == unquote(parts[0]).casefold()), None) if len(parts) == 3 else None
        if src is None:
            return None
        num, _d, ext = parts[2].partition(".")
        return iptv.Channel(name=name, url=iptv_more.film_url(src, parts[1], num, ext), source=src.get("name", ""), kind=parts[1], num=num)

    # ---------------------------------------------------------------- guide, archive, plans
    def show_guide(self) -> None:
        from .tv_guide import TvGuide
        if self._guide_win is None:
            self._guide_win = TvGuide(self)
        self._guide_win.show()
        self._guide_win.raise_()
        self._guide_win.activateWindow()

    def show_plans(self) -> None:
        d = PlansDialog(self.planner, self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.show()

    def _record_at(self, c: iptv.Channel) -> None:
        d = RecordDialog(c, self)
        if d.exec():
            a, b = d.times()
            self.planner.record(c, "", a, b)

    def watch(self, c: iptv.Channel) -> None:
        """From the guide or a reminder: the channel, with the Player in sight."""
        win = self.window()
        if hasattr(win, "show_page"):
            win.show_page("player")
        self.play_channel(c)

    def catch_up(self, c: iptv.Channel, prog) -> None:
        """What was on before, from its beginning."""
        try:
            url = iptv_more.catchup_url(c, prog.start, prog.stop)
        except iptv.IptvError as e:
            self.said.emit(str(e))
            return
        self.play_film.emit(iptv.Channel(name=f"{prog.title} – {c.name}, {iptv.fmt_clock(prog.start)}", url=url, source=c.source,
                                         headers=c.headers, kind="archive"))

    def last(self) -> bool:
        """Back to the channel before this one (and again: back to this one)."""
        if self._before is None:
            return False
        self.play_channel(self._before)
        return True

    def shutdown(self):
        self._closed = True
        self.planner.shutdown()
        if self._guide_win is not None:
            self._guide_win.close()


def _esc(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
