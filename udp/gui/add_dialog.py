"""'Add download' dialog – one or many links, quality, folder, advanced options."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QToolButton, QVBoxLayout,
                               QWidget)

from ..config import Settings
from ..converter import PRESETS
from ..detect import detect_kind
from ..engine.media_engine import FORMAT_PRESETS, get_info
from ..manager import DownloadManager
from ..models import Kind
from ..postprocess import parse_expected
from ..utils import extract_urls, sanitize_filename
from . import theme
from .bridge import run_in_thread


class AddDialog(QDialog):
    open_grabber = Signal(str)

    def __init__(self, manager: DownloadManager, settings: Settings, text: str = "",
                 extra: dict | None = None, parent=None):
        super().__init__(parent)
        self.m = manager
        self.s = settings
        self.extra = extra or {}
        self._kinds: dict[str, str] = {}
        self.setWindowTitle("Add download")
        self.setWindowIcon(theme.icon("download", theme.ACCENT))
        self.resize(640, 0)

        title = QLabel("Add download", objectName="title")
        hint = QLabel("Paste links (one per line): files, video pages (YouTube, Facebook, Instagram, X… "
                      "1,800+ sites), photo posts & galleries, magnet links (or just a torrent's info hash), .torrent files, Google Drive / "
                      "Dropbox / OneDrive shares, DOIs and arXiv papers.", objectName="hint")
        hint.setWordWrap(True)

        self.urls = QPlainTextEdit()
        self.urls.setPlaceholderText("https://…")
        self.urls.setFixedHeight(90)
        self.urls.setPlainText(text)
        self.detect_label = QLabel("", objectName="hint")
        self._debounce = QTimer(self, singleShot=True, interval=350)
        self._debounce.timeout.connect(self._detect)
        self.urls.textChanged.connect(self._debounce.start)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.folder = QLineEdit(placeholderText="Automatic (Downloads\\<category>)")
        browse = QToolButton(icon=theme.icon("folder-outline"))
        browse.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        browse.clicked.connect(self._browse)
        frow = QHBoxLayout()
        frow.addWidget(self.folder)
        frow.addWidget(browse)
        form.addRow("Save to", frow)
        self.filename = QLineEdit(placeholderText="Automatic (from server)")
        form.addRow("File name", self.filename)
        self.quality = QComboBox()
        for key, (label, _a, _h) in FORMAT_PRESETS.items():
            self.quality.addItem(label, key)
        idx = self.quality.findData(settings.media_format)
        self.quality.setCurrentIndex(max(0, idx))
        self.info_btn = QPushButton(theme.icon("information-outline"), "Get video info")
        self.info_btn.clicked.connect(self._fetch_info)
        qrow = QHBoxLayout()
        qrow.addWidget(self.quality, 1)
        qrow.addWidget(self.info_btn)
        self.quality_row = QWidget()
        self.quality_row.setLayout(qrow)
        qrow.setContentsMargins(0, 0, 0, 0)
        form.addRow("Video quality", self.quality_row)
        # Phase 37: news stories / web pages – their article saved as PDF or e-book instead of the page
        from ..article import FORMATS
        self.article = QCheckBox("Save web pages as articles")
        self.article.setToolTip("Save as article")
        self.article_fmt = QComboBox()
        for key, (label, _ext) in FORMATS.items():
            self.article_fmt.addItem(label, key)
        self.article_fmt.setCurrentIndex(max(0, self.article_fmt.findData(settings.article_format)))
        self.article_fmt.setEnabled(False)
        self.article.toggled.connect(self.article_fmt.setEnabled)
        self.article.toggled.connect(lambda _on: self._detect())
        arow = QHBoxLayout()
        arow.addWidget(self.article)
        arow.addWidget(self.article_fmt, 1)
        form.addRow("Web pages", arow)
        self.info_label = QLabel("", objectName="hint")
        self.info_label.setWordWrap(True)
        self.info_label.setVisible(False)
        form.addRow("", self.info_label)

        # advanced
        self.adv_toggle = QPushButton(theme.icon("tune-variant"), "Advanced options")
        self.adv_toggle.setCheckable(True)
        self.adv = QGroupBox()
        af = QFormLayout(self.adv)
        self.connections = QSpinBox(minimum=0, maximum=32, value=0, specialValueText="Default")
        af.addRow("Connections", self.connections)
        self.limit = QSpinBox(minimum=0, maximum=10_000_000, value=0, suffix=" KB/s",
                              specialValueText="No limit", singleStep=100)
        af.addRow("Speed limit", self.limit)
        self.referer = QLineEdit(self.extra.get("referer", ""))
        af.addRow("Referer", self.referer)
        self.cookies = QLineEdit(self.extra.get("cookies", ""), placeholderText="name=value; …")
        af.addRow("Cookies", self.cookies)
        self.checksum = QLineEdit(placeholderText="sha256:… or md5:… (optional)")
        af.addRow("Checksum", self.checksum)
        self.password = QLineEdit(placeholderText="archive password (optional)")
        self.password.setEchoMode(QLineEdit.Password)
        af.addRow("Archive password", self.password)
        self.extract = QCheckBox("Extract archive after download")
        self.extract.setChecked(settings.auto_extract)
        af.addRow("", self.extract)
        self.convert = QComboBox()
        self.convert.addItem("Don't convert", "")
        for key, (label, _e, _k) in PRESETS.items():
            self.convert.addItem(label, key)
        af.addRow("Convert after", self.convert)
        self.adv.setVisible(False)
        self.adv_toggle.toggled.connect(self._toggle_adv)

        if self.extra.get("filename"):
            self.filename.setText(self.extra["filename"])

        btns = QHBoxLayout()
        btns.addWidget(self.adv_toggle)
        tor = QPushButton(theme.icon("magnet"), "Open .torrent…")
        tor.clicked.connect(self._open_torrent)
        btns.addWidget(tor)
        btns.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        later = QPushButton(theme.icon("playlist-plus"), "Add to queue")
        later.clicked.connect(lambda: self._accept(False))
        now = QPushButton(theme.icon("download", "#ffffff"), "Download now", objectName="primary")
        now.setDefault(True)
        now.clicked.connect(lambda: self._accept(True))
        for b in (cancel, later, now):
            btns.addWidget(b)

        lay = QVBoxLayout(self)
        lay.addWidget(title)
        lay.addWidget(hint)
        # Phase 93: once, the first time – what you may download (the owner's legal plan, 22 Nov)
        self.rights = QLabel("Download only what you have the right to: your own files, free or openly licensed "
                             "ones, or what the site lets you save.", objectName="hint", wordWrap=True)
        self.rights.setVisible(not getattr(self.s, "rights_note_seen", False))
        lay.addWidget(self.rights)
        lay.addWidget(self.urls)
        lay.addWidget(self.detect_label)
        lay.addLayout(form)
        lay.addWidget(self.adv)
        lay.addLayout(btns)
        self._detect()

    # ---------------------------------------------------------------------
    def _toggle_adv(self, on):
        self.adv.setVisible(on)
        self.adjustSize()

    def showEvent(self, e):
        super().showEvent(e)
        self.adjustSize()

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Save to", self.folder.text() or self.s.download_dir)
        if d:
            self.folder.setText(d)

    def url_list(self) -> list[str]:
        return extract_urls(self.urls.toPlainText())

    def _detect(self):
        urls = self.url_list()
        if urls[:1] != [getattr(self, "_info_for", None)] and hasattr(self, "info_label"):
            self.info_label.setText("")              # the info shown was for another link
            self.info_label.setVisible(False)
            self._info_for = None
        self._kinds = {u: self._kinds.get(u) or detect_kind(u) for u in urls}
        counts = {"http": 0, "media": 0, "gallery": 0, "torrent": 0}
        for k in self._kinds.values():
            counts[k] = counts.get(k, 0) + 1
        labels = {"http": ("file link", "file links"), "media": ("video/audio link", "video/audio links"),
                  "gallery": ("image gallery", "image galleries"), "torrent": ("torrent", "torrents")}
        if getattr(self, "article", None) is not None and self.article.isChecked() and counts["http"]:
            labels["http"] = ("web page / file link", "web pages / file links")
        parts = [f"{n} {labels[k][n > 1]}" for k, n in counts.items() if n]
        self.detect_label.setText(("Detected: " + ", ".join(parts)) if parts else "")
        media = counts["media"]
        self.quality_row.setEnabled(media > 0)
        self.info_btn.setEnabled(media == 1 and len(urls) == 1)
        self.filename.setEnabled(len(urls) <= 1 and counts["torrent"] == 0 and counts["gallery"] == 0)

    def _open_torrent(self):
        from pathlib import Path
        files, _ = QFileDialog.getOpenFileNames(self, "Open .torrent files", "", "Torrent files (*.torrent)")
        if files:
            cur = self.urls.toPlainText().strip()
            add = "\n".join(Path(f).resolve().as_uri() for f in files)
            self.urls.setPlainText((cur + "\n" + add).strip())

    def _fetch_info(self):
        urls = self.url_list()
        if not urls:
            return
        self.info_label.setVisible(True)
        self.info_label.setText("Fetching info…")
        self.info_btn.setEnabled(False)
        asked = urls[0]
        self._info_for = asked

        def still_wanted() -> bool:
            # the dialog closed, or the link was changed while fetching: this answer is for something else
            return self.isVisible() and self._info_for == asked and self.url_list()[:1] == [asked]

        def done(info):
            self._detect()
            if not still_wanted():
                return
            if info.is_playlist:
                self.info_label.setText(f"📃 Playlist: <b>{info.title}</b> – {len(info.entries)} videos. "
                                        "Use the Link Grabber to choose which ones.")
                r = QMessageBox.question(self, "Playlist",
                                         f"This is a playlist with {len(info.entries)} videos.\n"
                                         "Open it in the Link Grabber to pick videos?")
                if r == QMessageBox.Yes:
                    self.open_grabber.emit(urls[0])
                    self.reject()
                return
            dur = f" · {int(info.duration // 60)}:{int(info.duration % 60):02d}" if info.duration else ""
            qs = ", ".join(f"{h}p" for h in info.heights[:8]) or "single quality"
            self.info_label.setText(f"🎬 <b>{info.title}</b>{dur}<br>Available: {qs}")

        def fail(msg):
            self._detect()
            if still_wanted():
                self.info_label.setText(f"<span style='color:{theme.ERR}'>{msg}</span>")
        run_in_thread(lambda: get_info(urls[0], self.s), done, fail)

    def _accept(self, start_now: bool):
        urls = self.url_list()
        if not urls:
            QMessageBox.warning(self, "Add download", "Please paste at least one valid link – http/https/ftp, a "
                                "magnet link, or a torrent's info hash on a line of its own.")
            return
        if self.checksum.text().strip():
            try:
                parse_expected(self.checksum.text())
            except ValueError as e:
                QMessageBox.warning(self, "Checksum", str(e))
                return
        dups = [u for u in urls if self.m.find_by_url(u)]
        if dups:
            r = QMessageBox.question(self, "Already in the list",
                                     f"{len(dups)} link(s) are already in your download list.\n"
                                     "Add them again?", QMessageBox.Yes | QMessageBox.No)
            if r != QMessageBox.Yes:
                urls = [u for u in urls if u not in dups]
                if not urls:
                    self.reject()
                    return
        folder = self.folder.text().strip()
        if folder:
            os.makedirs(folder, exist_ok=True)
        name = sanitize_filename(self.filename.text()) if (self.filename.text().strip() and len(urls) == 1) else ""
        from ..utils import looks_like_file_url
        for u in urls:
            kind = self._kinds.get(u) or detect_kind(u)
            art_fmt = ""
            if self.article.isChecked() and kind == Kind.HTTP.value and u.lower().startswith(("http://", "https://")) \
                    and not looks_like_file_url(u):
                kind, art_fmt = Kind.ARTICLE.value, self.article_fmt.currentData()
            self.m.add(
                u, start_now=start_now, kind=kind, article_format=art_fmt,
                filename=name or None,
                save_dir=folder or None,
                media_format=self.quality.currentData() if kind == Kind.MEDIA.value else "",
                connections=self.connections.value(),
                speed_limit_kbps=self.limit.value(),
                referer=self.referer.text().strip(),
                cookies=self.cookies.text().strip(),
                cookie_url=self.extra.get("cookie_url", "") if self.cookies.text().strip() == self.extra.get(
                    "cookies", "") else "",                  # (typed cookies: for the link itself)
                user_agent=self.extra.get("user_agent", ""),
                expected_checksum=self.checksum.text().strip(),
                archive_password=self.password.text(),
                auto_extract=self.extract.isChecked(),
                convert_preset=self.convert.currentData() or "",
            )
        if not getattr(self.s, "rights_note_seen", False):
            self.s.rights_note_seen = True
            try:
                from .. import config
                config.save(self.s)
            except Exception:  # noqa: BLE001
                pass
        self.accept()
