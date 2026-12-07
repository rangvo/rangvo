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

from .. import iptv
from ..config import Settings
from . import theme
from .bridge import run_in_thread, ui

ALL, FAVS, RECENT = "__all__", "__favs__", "__recent__"
MAX_RECENT = 30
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
        more.setMenu(mm)
        more.setPopupMode(QToolButton.InstantPopup)
        top = QHBoxLayout()
        top.addWidget(self.source, 1)
        top.addWidget(add)
        top.addWidget(more)
        self.group = QComboBox()
        self.group.currentIndexChanged.connect(self._fill)
        self.search = QLineEdit(placeholderText="Search channels…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self._search_timer.start())
        self._search_timer = QTimer(self, singleShot=True, interval=250)
        self._search_timer.timeout.connect(self._fill)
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
        lay.addWidget(self.group)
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
        self._fill_groups()
        self._fill()
        self._status()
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
        self._refresh_texts()
        self._show_info(self.list.currentRow())
        self._status()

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
        self.group.addItem(theme.icon("television"), "All channels", ALL)
        self.group.addItem(theme.icon("star"), "Favourites", FAVS)
        self.group.addItem(theme.icon("history"), "Recently watched", RECENT)
        for g in sorted({c.group for c in self.channels if c.group}, key=str.lower):
            self.group.addItem(g, g)
        self.group.setCurrentIndex(max(0, self.group.findData(cur)))
        self.group.blockSignals(False)

    def _filtered(self) -> list[iptv.Channel]:
        src, grp = self.source.currentData(), self.group.currentData()
        q = self.search.text().strip().lower()
        chans = self.channels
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
        if nxt:
            lines.append(f"Next {iptv.fmt_clock(nxt.start)}: {_esc(nxt.title)}")
        if not cur and not nxt and self.guide:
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
        if 0 <= row < len(self.shown):
            self.play_channel(self.shown[row])

    def play_channel(self, c: iptv.Channel):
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
        fav = c.key in self.s.iptv_favorites
        m = QMenu(self)
        m.addAction(theme.icon("play"), "Watch", lambda: self.play_row(row))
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
        self._save()
        if self.group.currentData() == FAVS:
            self._fill()
        else:
            self._refresh_texts()

    def shutdown(self):
        self._closed = True


def _esc(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
