"""Auto-edit recipes for the video editor (Phase E).

A compact dialog that surfaces the recipes of :mod:`udp.vauto` (talking video → Short, clean up a
talk, music montage) outside the Smart window, with the same controls the Smart window uses.  The
finding runs in the background through ``vauto.find`` and the result is applied through the editor's
own ``apply`` (one Undo step) – nothing is kept in a dialog-only dictionary.
"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
                               QLabel, QProgressBar, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from .. import vauto, vsmart
from .. import vedit as ve
from .bridge import ui

log = logging.getLogger(__name__)

# The order the recipes are offered in (the three named recipes of vauto.RECIPES).
RECIPE_ORDER = ("short", "clean", "montage")


class AutoEditRecipesDialog(QDialog):
    """Compact auto-edit recipes window (find → apply), wired to vauto.find and EditorTab.apply."""

    RECIPES = vauto.RECIPES
    MODES = vauto.MODES

    def __init__(self, editor, parent=None):
        super().__init__(parent or editor)
        self.ed = editor
        self.result = None
        self.stop = threading.Event()
        self.worker: threading.Thread | None = None
        self._mode = RECIPE_ORDER[0]
        self.setWindowTitle("Auto-edit recipes")
        self.setModal(True)
        self.resize(460, 620)
        self.setMinimumWidth(360)
        self._build_ui()
        self._on_recipe_changed()

    # ---------------------------------------------------------------- the window
    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        self.intro = QLabel("", objectName="hint", wordWrap=True)
        lay.addWidget(self.intro)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        self.form = QFormLayout()
        self.form.setContentsMargins(0, 0, 0, 0)
        v.addLayout(self.form)

        self.recipe_c = QComboBox()
        self.recipe_c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.recipe_c.setMinimumContentsLength(18)
        for key in RECIPE_ORDER:
            label, tip = vauto.RECIPES[key]
            self.recipe_c.addItem(label, key)
            self.recipe_c.setItemData(self.recipe_c.count() - 1, tip, Qt.ToolTipRole)
        self.recipe_c.currentIndexChanged.connect(self._on_recipe_changed)
        self.form.addRow("Recipe", self.recipe_c)

        # aliases used by callers/tests that name the selector differently
        self.mode_c = self.recipe_c
        self.recipes_c = self.recipe_c
        self.recipe_combo = self.recipe_c
        self.mode_combo = self.recipe_c

        # ---- the speech recipes (short / clean)
        self.a_quiet = QCheckBox("Cut out the quiet parts")
        self.a_quiet.setChecked(True)
        self.form.addRow("", self.a_quiet)

        self.a_fillers = QCheckBox("Cut out “um”, “uh” …")
        self.a_fillers.setChecked(True)
        self.form.addRow("", self.a_fillers)

        self.a_reframe = QCheckBox("Keep the speaker in the tall frame (auto reframe)")
        self.a_reframe.setChecked(True)
        self.form.addRow("", self.a_reframe)

        self.a_look = QComboBox()
        for k, (label, _look) in vauto.CAPTION_LOOKS.items():
            self.a_look.addItem(label, k)
        self.form.addRow("Captions", self.a_look)

        self.a_words = QSpinBox(minimum=1, maximum=8, value=4)
        self.a_words.setToolTip("Words at a time")
        self.form.addRow("Words at a time", self.a_words)

        self.model = QComboBox()
        self._fill_models()
        self.form.addRow("Speech model", self.model)

        self.lang = QComboBox()
        for k, value in vsmart.LANGUAGES.items():
            self.lang.addItem(value, k)
        self.form.addRow("Language", self.lang)

        self.translate = QCheckBox("Translate to English")
        self.form.addRow("", self.translate)

        self.model_note = QLabel("The model is downloaded once (from Hugging Face) – after that everything works "
                                 "without the internet.", objectName="hint", wordWrap=True)
        v.addWidget(self.model_note)

        # ---- the music recipe (montage)
        self.a_every = QComboBox()
        for k, label in vauto.EVERY.items():
            self.a_every.addItem(label, k)
        self.a_every.setCurrentIndex(max(0, self.a_every.findData(2)))
        self.form.addRow("Cut", self.a_every)

        self.a_pick = QComboBox()
        for k, label in vauto.PICKS.items():
            self.a_pick.addItem(label, k)
        self.a_pick.setCurrentIndex(max(0, self.a_pick.findData("middle")))
        self.form.addRow("Use", self.a_pick)

        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)

        self.prog = QProgressBar()
        self.prog.setRange(0, 1000)
        self.prog.setTextVisible(False)
        self.prog.setMaximumHeight(14)
        self.progress = self.prog
        self.progress_bar = self.prog
        lay.addWidget(self.prog)

        self.status = QLabel("", wordWrap=True)
        self.status_label = self.status
        self.status_text = self.status
        lay.addWidget(self.status)

        bb = QDialogButtonBox()
        self.find_b = bb.addButton("Find", QDialogButtonBox.ActionRole)
        self.run_b = self.find_b
        self.apply_b = bb.addButton("Apply", QDialogButtonBox.AcceptRole)
        self.apply_b.setObjectName("primary")
        self.apply_b.setEnabled(False)
        self.stop_b = bb.addButton("Stop", QDialogButtonBox.RejectRole)
        self.close_b = bb.addButton("Close", QDialogButtonBox.RejectRole)
        self.stop_b.hide()
        self.find_b.clicked.connect(self.start)
        self.apply_b.clicked.connect(self.apply_result)
        self.stop_b.clicked.connect(self.stop.set)
        self.close_b.clicked.connect(self.reject)
        lay.addWidget(bb)

    def _fill_models(self):
        current = self.model.currentData() if hasattr(self, "model") else "base"
        self.model.clear()
        for k, (label, _repo, _mb) in vsmart.WHISPER_MODELS.items():
            self.model.addItem(label + ("  ✓ on this PC" if vsmart.have_model(k) else ""), k)
        idx = self.model.findData(current or "base")
        self.model.setCurrentIndex(max(0, idx))

    # ---------------------------------------------------------------- recipe rows
    def _row(self, widget, visible: bool):
        try:
            self.form.setRowVisible(widget, bool(visible))
        except (AttributeError, TypeError):
            widget.setVisible(bool(visible))

    def _on_recipe_changed(self, *_args):
        self._mode = self.recipe_c.currentData() or RECIPE_ORDER[0]
        if self._mode == "short":
            self.intro.setText(vauto.RECIPES["short"][1] + " Select the talking clip.")
            self.a_words.setValue(4)
        elif self._mode == "clean":
            self.intro.setText(vauto.RECIPES["clean"][1] + " Select the talking clip.")
            self.a_words.setValue(5)
        else:
            self.intro.setText(vauto.RECIPES["montage"][1])
            self.a_every.setCurrentIndex(max(0, self.a_every.findData(2)))
            self.a_pick.setCurrentIndex(max(0, self.a_pick.findData("middle")))
        speech = self._mode in ("short", "clean")
        music = self._mode == "montage"
        for w in (self.a_quiet, self.a_fillers):
            self._row(w, speech)
        self._row(self.a_reframe, self._mode == "short")
        for w in (self.a_look, self.a_words, self.model, self.lang, self.translate):
            self._row(w, speech)
        self.model_note.setVisible(speech)
        self._row(self.a_every, music)
        self._row(self.a_pick, music)
        self.apply_b.setEnabled(False)
        self.result = None
        self.status.setText("")

    # ---------------------------------------------------------------- finding
    def options(self) -> dict:
        o: dict = {}
        if self._mode in ("short", "clean"):
            o["quiet"] = self.a_quiet.isChecked()
            o["fillers"] = self.a_fillers.isChecked()
            if self._mode == "short":
                o["reframe"] = self.a_reframe.isChecked()
            o["look"] = self.a_look.currentData()
            o["words"] = self.a_words.value()
            o["model"] = self.model.currentData()
            o["lang"] = self.lang.currentData()
            o["translate"] = self.translate.isChecked()
        elif self._mode == "montage":
            o["every"] = self.a_every.currentData()
            o["pick"] = self.a_pick.currentData()
        return o

    def _selected_clip_ids(self) -> list:
        p = self.ed.project
        tl = getattr(self.ed, "timeline", None)
        ids = [i for i in (tl.selected if tl is not None else ()) if any(c.id == i for c in p.clips)]
        if not ids and self._mode in ("short", "clean", "montage"):
            ids = [c.id for c in p.clips if not p.media_of(c).generated]
        return ids

    def start(self):
        if self.worker is not None and self.worker.is_alive():
            return
        mode = self._mode
        ids = self._selected_clip_ids()
        if not ids:
            self.status.setText("Select a clip on the timeline first.")
            return
        self.stop.clear()
        self.result = None
        self.apply_b.setEnabled(False)
        self.find_b.setEnabled(False)
        self.stop_b.show()
        self.prog.setValue(0)
        self.status.setText("Working…")
        o = self.options()
        snap = self.ed.project.copy()

        def say(text, frac=None):
            def go():
                if text:
                    self.status.setText(text)
                if frac is not None:
                    self.prog.setValue(int(frac * 1000))
            ui(go)

        def job():
            try:
                res = vauto.find(mode, snap, ids, o, say, self.stop)
            except (vsmart.Stopped, InterruptedError):
                ui(lambda: self._finished(None, "Stopped."))
            except (vsmart.SmartError, ve.EditError, vauto.AutoError) as e:
                msg = str(e)
                ui(lambda m=msg: self._finished(None, m))
            except Exception as e:  # noqa: BLE001
                log.exception("auto-edit recipe")
                msg = f"{e.__class__.__name__}: {e}"
                ui(lambda m=msg: self._finished(None, m))
            else:
                ui(lambda r=res: self._finished(r, r.get("summary", "")))

        self.worker = threading.Thread(target=job, daemon=True, name="udp-auto-edit")
        self.worker.start()

    # (names a caller may use for the same action)
    def run(self):
        self.start()

    def _run(self):
        self.start()

    def _finished(self, res, text):
        self.result = res
        self.status.setText(text)
        self.find_b.setEnabled(True)
        self.stop_b.hide()
        if res is not None:
            self.prog.setValue(1000)
            self.apply_b.setEnabled(bool(res.get("ok")))
        self._fill_models()

    def apply_result(self):
        res = self.result
        if not res or not res.get("ok"):
            return
        if self.ed.apply(res["edit"], res.get("done", "")):
            if res.get("select"):
                self.ed.timeline.set_selection(set(res["select"]))
            self.accept()

    def reject(self):
        self.stop.set()
        super().reject()


# Names kept as aliases so imports that call the window a slightly different thing still work.
AutoEditRecipeDialog = AutoEditRecipesDialog
RecipesDialog = AutoEditRecipesDialog
RecipeDialog = AutoEditRecipesDialog
AutoEditDialog = AutoEditRecipesDialog
