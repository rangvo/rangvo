"""Two "never leave the app" tools (Phase 44), opened from the Act-on-file menu of any song or book:

* `TagsDialog` – edit a song's tags and cover picture, or the shared tags of a whole album at once
  (udp/audio_tags.py, with the bundled FFmpeg).
* `EbookConvertDialog` – turn books into EPUB, PDF or text (and Kindle AZW3/MOBI when Calibre is installed)
  (udp/ebook_convert.py, in the PDF helper process), optionally adding the results to the Library.

Slow work (reading tags of many files, saving, converting) runs off the window thread; progress comes back
through `bridge.ui`, so the window never freezes.
"""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout, QWidget)

from .. import audio_tags as at
from .. import ebook_convert as ec
from ..formats import REFLOW_EXTS
from . import theme
from .bridge import init_ui_relay, run_in_thread, ui

COVER = 180
_DIFFERENT = "(different in each file – leave empty to keep)"


def _dur(seconds: float) -> str:
    s = int(round(seconds or 0))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _hint(text: str) -> QLabel:
    lb = QLabel(text, objectName="hint")
    lb.setWordWrap(True)
    return lb


# =============================================================================== tags & cover
class TagsDialog(QDialog):
    def __init__(self, parent, paths: list[str]):
        super().__init__(parent)
        init_ui_relay()
        self.paths = [p for p in paths if at.can_tag(p)]
        self.many = len(self.paths) > 1
        self.setWindowTitle(f"Tags & cover – {len(self.paths)} files" if self.many
                            else f"Tags & cover – {os.path.basename(self.paths[0]) if self.paths else ''}")
        self.resize(720, 460)
        self._initial: dict = {}
        self._new_cover: bytes | None = None
        self._remove = False
        self._coverable = any(at.can_cover(p) for p in self.paths)

        form = QFormLayout()
        self.fields: dict[str, QLineEdit] = {}
        for key, label in at.FIELDS:
            le = QLineEdit()
            le.setMaxLength(1000)
            if self.many and key in ("title", "track"):
                le.setEnabled(False)
                le.setPlaceholderText("(set per song – open one file to change it)")
            self.fields[key] = le
            form.addRow(label, le)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.pic.setFixedSize(COVER, COVER)
        self.pic.setObjectName("card")
        self.choose_b = QPushButton(theme.icon("image-plus-outline"), "Choose picture…")
        self.choose_b.clicked.connect(self._choose)
        self.remove_b = QPushButton(theme.icon("image-remove-outline"), "Remove picture")
        self.remove_b.clicked.connect(self._remove_cover)
        for b in (self.choose_b, self.remove_b):
            b.setEnabled(self._coverable)
        side = QVBoxLayout()
        side.addWidget(self.pic)
        side.addWidget(self.choose_b)
        side.addWidget(self.remove_b)
        if not self._coverable:
            side.addWidget(_hint("This format can't hold a cover picture."))
        side.addStretch(1)
        top = QHBoxLayout()
        top.addLayout(form, 1)
        top.addLayout(side)

        self.guess_b = QPushButton(theme.icon("form-textbox"), "Fill from file name")
        self.guess_b.setToolTip("Fill from file names")
        self.guess_b.clicked.connect(self._guess)
        self.guess_b.setVisible(not self.many)
        self.status = _hint("Reading the tags…")
        self.bar = QProgressBar()
        self.bar.hide()
        self.bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.bb.accepted.connect(self._save)
        self.bb.rejected.connect(self.reject)
        self.bb.button(QDialogButtonBox.Save).setEnabled(False)
        bottom = QHBoxLayout()
        bottom.addWidget(self.guess_b)
        bottom.addStretch(1)
        bottom.addWidget(self.bb)
        lay = QVBoxLayout(self)
        lay.addLayout(top, 1)
        lay.addWidget(self.status)
        lay.addWidget(self.bar)
        lay.addLayout(bottom)
        self._set_cover(None)
        run_in_thread(self._load, self._loaded, self._load_failed)

    # ---- reading
    def _load(self):
        infos = [at.read(p) for p in self.paths]
        cover = None
        for p, info in zip(self.paths, infos):
            if info["has_cover"]:
                cover = at.read_cover(p)
                break
        return infos, cover

    def _loaded(self, res):
        infos, cover = res
        for key, le in self.fields.items():
            values = {info["tags"].get(key, "") for info in infos}
            if len(values) == 1:
                self._initial[key] = values.pop()
                if le.isEnabled():
                    le.setText(self._initial[key])
            else:
                self._initial[key] = None                 # different in each file
                le.setPlaceholderText(_DIFFERENT)
        self._set_cover(cover)
        n_cov = sum(1 for i in infos if i["has_cover"])
        length = _dur(sum(i["duration"] for i in infos))
        self.status.setText(f"{len(infos)} files · {length} in all · {n_cov} with a cover picture" if self.many
                            else f"{length} · {'has' if n_cov else 'no'} cover picture · "
                                 f"{os.path.splitext(self.paths[0])[1].lstrip('.').upper()}")
        self.bb.button(QDialogButtonBox.Save).setEnabled(True)

    def _load_failed(self, msg):
        self.status.setText(f"Can't read the tags: {msg}")

    # ---- cover
    def _set_cover(self, data: bytes | None):
        pm = QPixmap()
        if data and pm.loadFromData(data):
            self.pic.setPixmap(pm.scaled(COVER, COVER, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            theme.icon_pixmap(self.pic, "music-note-outline", theme.MUTED, size=96)

    def _choose(self):
        path, _f = QFileDialog.getOpenFileName(self, "Cover picture", "",
                                               "Pictures (*.jpg *.jpeg *.png *.webp *.bmp *.gif *.tif *.tiff)")
        if not path:
            return
        try:
            with open(path, "rb") as f:
                raw = f.read(30 * 1024 * 1024)
            data, _mime, w, h = at.prepare_cover(raw)
        except (OSError, at.TagError) as e:
            QMessageBox.warning(self, "Cover picture", str(e))
            return
        self._new_cover, self._remove = data, False
        self._set_cover(data)
        self.status.setText(f"New cover: {w} × {h}" + (" (scaled down)" if len(data) != len(raw) else ""))

    def _remove_cover(self):
        self._new_cover, self._remove = None, True
        self._set_cover(None)
        self.status.setText("The cover picture will be removed when you save.")

    def _guess(self):
        for key, value in at.guess_from_name(self.paths[0]).items():
            le = self.fields.get(key)
            if le is not None and le.isEnabled() and not le.text().strip():
                le.setText(value)

    # ---- saving
    def changes(self) -> dict:
        out = {}
        for key, le in self.fields.items():
            if not le.isEnabled():
                continue
            text, first = le.text().strip(), self._initial.get(key, "")
            if first is None:                              # differed between files: only a typed value changes it
                if text:
                    out[key] = text
            elif text != (first or ""):
                out[key] = text                            # ("" clears it)
        return out

    def _save(self):
        changes = self.changes()
        if not changes and self._new_cover is None and not self._remove:
            self.accept()
            return
        self.bb.setEnabled(False)
        self.bar.setValue(0)
        self.bar.show()
        self.status.setText("Saving…")
        cover, remove = self._new_cover, self._remove

        def work():
            return at.write_many(self.paths, changes, cover, remove,
                                 progress=lambda f: ui(lambda: self.bar.setValue(int(f * 100))))
        run_in_thread(work, self._saved, self._save_failed)

    def _saved(self, results):
        bad = [(p, e) for p, e in results if e]
        if bad:
            self.bb.setEnabled(True)
            self.bar.hide()
            QMessageBox.warning(self, "Tags", f"{len(results) - len(bad)} of {len(results)} saved.\n\n"
                                + "\n".join(f"• {os.path.basename(p)}: {e}" for p, e in bad[:8]))
            self.status.setText("Some files weren't changed – see the message.")
            return
        self.accept()

    def _save_failed(self, msg):
        self.bb.setEnabled(True)
        self.bar.hide()
        self.status.setText(f"Couldn't save: {msg}")


# =============================================================================== e-book converter
class EbookConvertDialog(QDialog):
    def __init__(self, parent, paths: list[str], open_fn=None, add_to_library=None):
        super().__init__(parent)
        init_ui_relay()
        self.paths = [p for p in paths if ec.can_convert(p)]
        self.open_fn, self.add_to_library = open_fn, add_to_library
        self.outputs: list[str] = []
        self._stop: threading.Event | None = None
        self.setWindowTitle(f"Convert {len(self.paths)} books" if len(self.paths) > 1
                            else f"Convert – {os.path.basename(self.paths[0]) if self.paths else ''}")
        self.resize(620, 470)

        names = ", ".join(os.path.basename(p) for p in self.paths[:3]) + (" …" if len(self.paths) > 3 else "")
        head = QLabel(names)
        head.setWordWrap(True)
        self.target = QComboBox()
        keys = ec.targets_for(self.paths[0]) if len(self.paths) == 1 else (
            ["epub", "pdf", "txt"] + (["azw3", "mobi"] if ec.calibre_exe() else []))
        for k in keys:
            self.target.addItem(ec.TARGETS[k][0], k)
        self.target.currentIndexChanged.connect(self._target_changed)
        self.page = QComboBox()
        for k, (label, _w, _h) in ec.PAGE_SIZES.items():
            self.page.addItem(label, k)
        self.font = QDoubleSpinBox(decimals=1, minimum=7, maximum=24, singleStep=0.5, value=11, suffix=" pt")
        self.pdf_opts = QWidget()
        pl = QFormLayout(self.pdf_opts)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addRow("Page size", self.page)
        pl.addRow("Text size", self.font)
        self.folder = QLineEdit(placeholderText="Next to each book")
        browse = QPushButton(theme.icon("folder-outline"), "…")
        browse.clicked.connect(self._pick_folder)
        frow = QHBoxLayout()
        frow.addWidget(self.folder, 1)
        frow.addWidget(browse)
        self.to_lib = QCheckBox("Add the new books to my Library")
        self.to_lib.setChecked(add_to_library is not None)
        self.to_lib.setVisible(add_to_library is not None)
        form = QFormLayout()
        form.addRow("Convert to", self.target)
        form.addRow("", self.pdf_opts)
        form.addRow("Save in", frow)
        form.addRow("", self.to_lib)
        self.kindle = _hint("Kindle: newer Kindles and the Kindle app take EPUB through Amazon's “Send to Kindle”. "
                            "For AZW3 / MOBI files, install Calibre (free, calibre-ebook.com) – they then appear "
                            "in the list above.")
        self.kindle.setVisible(not ec.calibre_exe())
        self.bar = QProgressBar()
        self.bar.hide()
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumHeight(110)
        self.log.hide()
        self.go_b = QPushButton(theme.icon("book-sync-outline", "ON_ACCENT"), "Convert", objectName="primary")
        self.go_b.clicked.connect(self._go)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.clicked.connect(lambda: self._stop and self._stop.set())
        self.stop_b.hide()
        self.open_b = QPushButton(theme.icon("book-open-variant"), "Open")
        self.open_b.clicked.connect(self._open_result)
        self.open_b.hide()
        self.show_b = QPushButton(theme.icon("folder-open-outline"), "Show in folder")
        self.show_b.clicked.connect(self._show_result)
        self.show_b.hide()
        close_b = QPushButton("Close")
        close_b.clicked.connect(self.reject)
        btns = QGridLayout()
        btns.addWidget(self.open_b, 0, 0)
        btns.addWidget(self.show_b, 0, 1)
        btns.setColumnStretch(2, 1)
        btns.addWidget(self.stop_b, 0, 3)
        btns.addWidget(self.go_b, 0, 4)
        btns.addWidget(close_b, 0, 5)
        lay = QVBoxLayout(self)
        lay.addWidget(head)
        lay.addLayout(form)
        lay.addWidget(self.kindle)
        lay.addStretch(1)
        lay.addWidget(self.bar)
        lay.addWidget(self.log)
        lay.addLayout(btns)
        self._target_changed()

    def fmt(self) -> str:
        return self.target.currentData() or "epub"

    def _target_changed(self, *_a):
        reflow = any(os.path.splitext(p)[1].lower() in REFLOW_EXTS for p in self.paths)
        self.pdf_opts.setVisible(self.fmt() == "pdf" and reflow)
        self.to_lib.setEnabled(self.fmt() in ("epub", "pdf", "azw3", "mobi"))

    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Save the converted books in", self.folder.text())
        if d:
            self.folder.setText(d)

    def _go(self):
        fmt, folder = self.fmt(), self.folder.text().strip()
        page, font = self.page.currentData(), float(self.font.value())
        self._stop = stop = threading.Event()
        self.go_b.setEnabled(False)
        self.stop_b.show()
        self.bar.setValue(0)
        self.bar.show()
        self.log.clear()
        self.log.show()
        paths = list(self.paths)
        n = len(paths)

        def say(text):
            ui(lambda: self.log.appendPlainText(text))

        def work():
            from .. import pdf_jobs
            results = []
            for i, src in enumerate(paths):
                if stop.is_set():
                    break
                name = os.path.basename(src)
                if ec.is_own_format(src, fmt):
                    results.append((src, "", "already in that format – skipped"))
                    say(f"• {name}: already {fmt.upper()} – skipped")
                    continue
                out = ec.output_path(src, fmt, folder)
                say(f"• {name} …")
                try:
                    r = pdf_jobs.run("ebook_convert", stop=stop, memory_mb=3072, timeout=3600,
                                     progress=lambda f, i=i: ui(lambda: self.bar.setValue(int((i + f) / n * 100))),
                                     src=src, out=out, fmt=fmt, page_size=page, font_size=font)
                    results.append((src, r["out"], " ".join(r.get("notes") or [])))
                    say(f"   ✓ {os.path.basename(r['out'])}" + (f" – {' '.join(r['notes'])}" if r.get("notes") else ""))
                except InterruptedError:
                    results.append((src, "", "stopped"))
                    say("   stopped")
                    break
                except Exception as e:  # noqa: BLE001 - one bad book doesn't stop the others
                    results.append((src, "", str(e)))
                    say(f"   ✗ {e}")
            return results
        run_in_thread(work, self._done, self._failed)

    def _done(self, results):
        self._stop = None
        self.stop_b.hide()
        self.go_b.setEnabled(True)
        self.bar.setValue(100)
        self.outputs = [o for _s, o, _n in results if o]
        ok = len(self.outputs)
        self.log.appendPlainText(f"\nConverted {ok} of {len(results)}.")
        if ok and self.add_to_library is not None and self.to_lib.isChecked() and self.to_lib.isEnabled():
            self.add_to_library(self.outputs)
            self.log.appendPlainText("Added to your Library.")
        self.open_b.setVisible(ok > 0 and self.open_fn is not None)
        self.show_b.setVisible(ok > 0)

    def _failed(self, msg):
        self._stop = None
        self.stop_b.hide()
        self.go_b.setEnabled(True)
        self.log.appendPlainText(f"Couldn't convert: {msg}")

    def _open_result(self):
        if self.outputs and self.open_fn is not None:
            self.open_fn(self.outputs[0], "")
            self.accept()

    def _show_result(self):
        if self.outputs:
            from .files import show_in_folder
            show_in_folder(self, self.outputs[0])

    def reject(self):
        if self._stop is not None:                         # closing while converting stops the work
            self._stop.set()
        super().reject()
