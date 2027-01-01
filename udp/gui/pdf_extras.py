"""Phase 65: PDF Tools → Forms (fill in / make), Sign digitally, Batch (a whole folder at once).

The work itself is in udp/pdf_forms.py, udp/pdf_sign.py and udp/pdf_batch.py; signing, checking signatures,
filling from a spreadsheet and every batch file run in the PDF helper process (pdf_jobs) so the window stays free
and Stop is immediate.
"""
from __future__ import annotations

import os
import threading

import pymupdf as fitz
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMenu, QToolButton,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QRadioButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import pdf_batch as pb
from .. import pdf_forms as pf
from .. import pdf_jobs
from .. import pdf_sequence as sq
from .. import pdf_sign as ps
from .. import pdf_tools as pt
from ..config import last_folder, remember_folder, save as save_settings
from ..utils import human_size
from . import spell_ui, theme
from .bridge import run_in_thread, ui
from .pdf_page import FileField, PdfView, Tool, open_with_password

PICTURE_FILTER = "Pictures (*.png *.jpg *.jpeg *.bmp *.webp);;All files (*)"
TABLE_FILTER = "Spreadsheets (*.csv *.xlsx *.xlsm);;All files (*)"


def _hint(text: str) -> QLabel:
    return QLabel(text, objectName="hint", wordWrap=True)


# ============================================================================ forms
class FieldDialog(QDialog):
    """Name (and choices) of a new field."""

    def __init__(self, parent, kind: str, name: str = ""):
        super().__init__(parent)
        self.setWindowTitle(pf.KINDS[kind][1])
        f = QFormLayout(self)
        self.name = QLineEdit(name)
        self.name.setPlaceholderText("e.g. Name, Date of birth")
        self.name.setToolTip("Field name")
        f.addRow("Name", self.name)
        self.choices = QPlainTextEdit()
        self.choices.setPlaceholderText("One choice per line")
        self.choices.setMaximumHeight(110)
        if kind in ("combo", "list", "radio"):
            f.addRow("Choices", self.choices)
        self.required = QCheckBox("Must be filled in")
        if kind != "signature":
            f.addRow("", self.required)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.kind = kind

    def values(self):
        return (self.name.text().strip(), [c for c in self.choices.toPlainText().splitlines() if c.strip()],
                self.required.isChecked())


class FormsTool(Tool):
    key = "forms"

    def __init__(self, page):
        super().__init__(page)
        self.doc = None
        self.path, self.password = "", ""
        self.dirty = False                    # Make a form: boxes added and not saved yet
        self.editors: dict[str, QWidget] = {}
        self.form_fields: list[pf.Field] = []
        self.file = FileField()
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.view = PdfView()
        self.view.page_changed.connect(lambda _p: self._overlays())
        self.view.canvas.rect_drawn.connect(self._drawn)
        self.fill_b = QPushButton(theme.icon("form-textbox"), "Fill in")
        self.make_b = QPushButton(theme.icon("form-select"), "Make a form")
        grp = QButtonGroup(self)
        for b in (self.fill_b, self.make_b):
            b.setCheckable(True)
            grp.addButton(b)
        self.fill_b.setChecked(True)
        self.fill_b.toggled.connect(lambda on: self._mode("fill" if on else "make"))
        self.panes = QStackedWidget()
        self.panes.addWidget(self._fill_pane())
        self.panes.addWidget(self._make_pane())
        modes = QHBoxLayout()
        modes.addWidget(self.fill_b)
        modes.addWidget(self.make_b)
        modes.addStretch()
        right = QVBoxLayout()
        right.addLayout(modes)
        right.addWidget(self.panes, 1)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(340)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(rw)
        split.setStretchFactor(0, 1)
        split.setSizes([680, 400])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(split, 1)
        lay.addWidget(self.result)

    # ------------------------------------------------------------------ panes
    def _fill_pane(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.count_l = QLabel("")
        self.form_box = QWidget()
        self.form_lay = QFormLayout(self.form_box)
        self.form_lay.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(self.form_box)
        self.none_l = _hint("This PDF has no boxes to fill in. Make them with Make a form.")
        self.none_l.hide()
        self.flatten = QCheckBox("Flatten (answers can't be changed later)")
        self.flatten.setToolTip("Flatten")
        clear = QPushButton("Clear answers")
        clear.clicked.connect(self._clear_answers)
        self.save_fill = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save filled copy",
                                     objectName="primary")
        self.save_fill.clicked.connect(self._save_filled)
        many = QPushButton(theme.icon("table-arrow-right"), "Fill many from a spreadsheet…")
        many.setToolTip("Fill many from a spreadsheet")
        many.clicked.connect(self._fill_many)
        row = QHBoxLayout()
        row.addWidget(clear)
        row.addStretch()
        row.addWidget(self.save_fill)
        v.addWidget(self.count_l)
        v.addWidget(self.none_l)
        v.addWidget(sc, 1)
        v.addWidget(self.flatten)
        v.addLayout(row)
        v.addWidget(many, 0, Qt.AlignLeft)
        return w

    def _make_pane(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(QLabel("<b>1. Choose a kind of box, then drag on the page where it goes</b>", wordWrap=True))
        self.kind_group = QButtonGroup(self)
        self.kind_group.setExclusive(False)
        grid = QVBoxLayout()
        icons = {"text": "form-textbox", "multiline": "text-box-outline", "check": "checkbox-marked-outline",
                 "radio": "radiobox-marked", "combo": "form-dropdown", "list": "format-list-bulleted",
                 "signature": "draw-pen"}
        self.kind_buttons = {}
        for k, (_t, label) in pf.KINDS.items():
            b = QPushButton(theme.icon(icons[k]), label)
            b.setCheckable(True)
            b.setStyleSheet("text-align:left; padding-left:8px;")
            b.toggled.connect(lambda on, k=k: self._pick_kind(k, on))
            self.kind_buttons[k] = b
            grid.addWidget(b)
        v.addLayout(grid)
        find = QPushButton(theme.icon("auto-fix"), "Find the blanks for me")
        find.setToolTip("Find the blanks")
        find.clicked.connect(self._find_blanks)
        v.addWidget(find, 0, Qt.AlignLeft)
        v.addWidget(QLabel("<b>2. Check the boxes</b>"))
        self.flist = QListWidget()
        self.flist.currentRowChanged.connect(lambda _r: self._select_field())
        self.flist.itemDoubleClicked.connect(lambda _i: self._rename())
        v.addWidget(self.flist, 1)
        row = QHBoxLayout()
        ren = QPushButton("Rename…")
        ren.clicked.connect(self._rename)
        rem = QPushButton(theme.icon("delete-outline"), "Delete")
        rem.clicked.connect(self._remove)
        row.addWidget(ren)
        row.addWidget(rem)
        row.addStretch()
        v.addLayout(row)
        self.save_form = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save the form",
                                     objectName="primary")
        self.save_form.clicked.connect(self._save_form)
        v.addWidget(QLabel("<b>3. Save</b> – a new file next to the original"))
        v.addWidget(self.save_form, 0, Qt.AlignRight)
        return w

    def _mode(self, mode: str):
        self.panes.setCurrentIndex(0 if mode == "fill" else 1)
        if mode == "fill":
            for b in self.kind_buttons.values():
                b.setChecked(False)
            self._load_fields()
        else:
            self._refresh_list()
        self._overlays()

    # ------------------------------------------------------------------ file
    def open_path(self, path):
        if not path or (path == self.path and self.doc):
            return
        if not os.path.isfile(path):
            self.file.restore()
            return
        if not self._keep_or_drop():
            self.file.restore()
            return
        doc, pw = open_with_password(self, path, need="forms")   # (filling in; making boxes needs more – below)
        if doc is None:
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path, self.dirty = doc, pw, path, False
        self.file.accept(path)
        self.view.set_doc(doc)
        self.result.clear()
        self._load_fields()
        self._refresh_list()
        if not self.form_fields and self.fill_b.isChecked():
            self.result.msg.setText("No boxes to fill in yet – Make a form puts them on the page.")

    def close_file(self):
        if not self._keep_or_drop():
            return
        if self.doc:
            self.doc.close()
        self.doc, self.path, self.password, self.dirty = None, "", "", False
        self.file.clear()
        self.view.set_doc(None)
        self.form_fields = []
        self._load_fields()
        self._refresh_list()
        self.result.clear()

    def _keep_or_drop(self) -> bool:
        """Boxes added and not saved: save them first?"""
        if not self.dirty:
            return True
        r = QMessageBox.question(self, "Forms", "The boxes you added aren't saved yet. Save the form first?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            self._save_form()
        return True

    def keep_changes(self) -> bool:
        return self._keep_or_drop()

    def unsaved(self) -> bool:
        """(Phase 80) boxes added here are saved as a new "…_form" copy – going to another tool keeps them here."""
        return False

    # ------------------------------------------------------------------ fill in
    def _load_fields(self):
        while self.form_lay.rowCount():
            self.form_lay.removeRow(0)
        self.editors = {}
        self.form_fields = pf.fields(self.doc) if self.doc else []
        fillable = [f for f in self.form_fields if f.kind not in ("signature", "button")]
        self.none_l.setVisible(bool(self.doc) and not fillable)
        self.count_l.setText(f"{len(fillable)} box{'es' if len(fillable) != 1 else ''} to fill in"
                             + (" – * must be filled in" if any(f.required for f in fillable) else "")
                             if self.doc else "")
        for f in fillable:
            ed = self._editor(f)
            ed.setEnabled(not f.read_only)
            label = QLabel(("* " if f.required else "") + f.name)
            label.setToolTip(f.label or f.name)
            label.setWordWrap(True)
            self.form_lay.addRow(label, ed)
            self.editors[f.name] = ed
        sig = [f for f in self.form_fields if f.kind == "signature"]
        if sig:
            self.form_lay.addRow(_hint(f"{len(sig)} place{'s' if len(sig) != 1 else ''} to sign – use "
                                       "Sign digitally."))

    def _editor(self, f: pf.Field) -> QWidget:
        if f.kind == "check":
            ed = QCheckBox()
            ed.setChecked(bool(f.value))
            ed.toggled.connect(lambda _v, n=f.name: self._changed(n))
        elif f.kind in ("radio", "combo", "list"):
            ed = QComboBox()
            if f.kind == "radio" or f.kind == "list":
                ed.addItem("", "")
            for c in f.choices:
                ed.addItem(c.replace("_", " ") if f.kind == "radio" else c, c)
            ed.setCurrentIndex(max(0, ed.findData(f.value)))
            ed.currentIndexChanged.connect(lambda _i, n=f.name: self._changed(n))
        elif f.kind == "multiline":
            ed = QPlainTextEdit(str(f.value or ""))
            spell_ui.install(ed)
            ed.setMaximumHeight(70)
            ed.textChanged.connect(lambda n=f.name: self._changed(n, later=True))
        else:
            ed = QLineEdit(str(f.value or ""))
            ed.editingFinished.connect(lambda n=f.name: self._changed(n))
        ed.installEventFilter(self)
        ed.setProperty("field", f.name)
        return ed

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.FocusIn and obj.property("field"):
            self._show_field(obj.property("field"))
        return super().eventFilter(obj, e)

    def _show_field(self, name: str):
        f = next((x for x in self.form_fields if x.name == name), None)
        if f and self.doc:
            self.view.go(f.page)
            self._overlays(highlight=name)

    def values(self) -> dict:
        out = {}
        for name, ed in self.editors.items():
            if isinstance(ed, QCheckBox):
                out[name] = ed.isChecked()
            elif isinstance(ed, QComboBox):
                out[name] = ed.currentData() or ""
            elif isinstance(ed, QPlainTextEdit):
                out[name] = ed.toPlainText()
            else:
                out[name] = ed.text()
        return out

    def _changed(self, name: str, later: bool = False):
        """Show the answer on the page at once (the copy in memory; the file is written by Save)."""
        if not self.doc:
            return
        if later:
            if not hasattr(self, "_late"):
                self._late = QTimer(self, singleShot=True, interval=600)
                self._late.timeout.connect(lambda: self._apply(self._late_name))
            self._late_name = name
            self._late.start()
            return
        self._apply(name)

    def _apply(self, name: str):
        if self.doc and name in self.editors:
            try:
                pf.set_values(self.doc, {name: self.values()[name]})
            except Exception:  # noqa: BLE001  (shown on save if it really doesn't work)
                pass
            self.view.refresh()

    def _clear_answers(self):
        for ed in self.editors.values():
            ed.blockSignals(True)
            if isinstance(ed, QCheckBox):
                ed.setChecked(False)
            elif isinstance(ed, QComboBox):
                ed.setCurrentIndex(0 if ed.itemData(0) == "" else ed.currentIndex())
            elif isinstance(ed, (QPlainTextEdit, QLineEdit)):
                ed.clear()
            ed.blockSignals(False)
        if self.doc:
            pf.set_values(self.doc, self.values())
            self.view.refresh()

    def _save_filled(self):
        if not self.doc:
            self.result.fail("Choose a PDF form first.")
            return
        if not self.editors:
            self.result.fail("This PDF has no boxes to fill in – Make a form first.")
            return
        if self.dirty:
            self.result.fail("Save the form you made first (Make a form → Save the form), then fill it in.")
            return
        vals = self.values()
        missing = pf.missing_required(self.doc, vals)
        if missing and QMessageBox.question(
                self, "Forms", "Still empty but required:\n\n" + "\n".join(missing[:12]) +
                "\n\nSave anyway?") != QMessageBox.Yes:
            return
        flat = self.flatten.isChecked()
        out = self.default_out(self.path, "_filled")
        self.job("fill_form", lambda r: (f"Saved {os.path.basename(r[0])} – {r[1]} answer"
                                         f"{'s' if r[1] != 1 else ''}" + (", flattened" if flat else ""), [r[0]]),
                 self.save_fill, busy="Saving…", path=self.path, out=out, values=vals, flatten=flat,
                 password=self.password)

    def _fill_many(self):
        if not self.doc or not self.editors:
            self.result.fail("Open a PDF form first (one with boxes to fill in).")
            return
        table, _ = QFileDialog.getOpenFileName(self, "A spreadsheet – one row per copy", last_folder(),
                                               TABLE_FILTER)
        if not table:
            return
        remember_folder(table)
        try:
            head, rows = pf.read_table(table, limit=5)
        except Exception as e:  # noqa: BLE001
            self.result.fail(str(e))
            return
        names = list(self.editors)
        matched = pf.match_columns(names, head)
        dlg = QDialog(self)
        dlg.setWindowTitle("Fill many from a spreadsheet")
        f = QFormLayout(dlg)
        got = ", ".join(f"{k}" for k in matched) or "none"
        left = [n for n in names if n not in matched]
        f.addRow(QLabel(f"<b>Filled from the columns:</b> {got}" +
                        (f"<br><b>Left empty</b> (no column with that name): {', '.join(left[:10])}"
                         + ("…" if len(left) > 10 else "") if left else ""), wordWrap=True))
        name_col = QComboBox()
        name_col.addItem("Row number", "")
        for h in head:
            name_col.addItem(h, h)
        guess = next((h for h in head if pf._key(h) in ("name", "fullname", "nam", "naam")), "")
        if guess:
            name_col.setCurrentIndex(name_col.findData(guess))
        f.addRow("Name each file by", name_col)
        out = FileField("Folder for the filled copies…", mode="folder", closable=False)
        out.set(os.path.join(os.path.dirname(table), os.path.splitext(os.path.basename(self.path))[0] + " – filled"),
                emit=False)
        f.addRow("Save into", out)
        flat = QCheckBox("Flatten (answers can't be changed)")
        flat.setChecked(self.flatten.isChecked())
        f.addRow("", flat)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Make the copies")
        bb.button(QDialogButtonBox.Ok).setEnabled(bool(matched))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if not matched:
            f.insertRow(1, QLabel("<span style='color:#e05555'>No column has the name of a field.</span> Name the "
                                  "columns like the fields: " + ", ".join(names[:8]), wordWrap=True))
        if dlg.exec() != QDialog.Accepted:
            return
        out_dir = out.path
        self.job("fill_table", lambda r: (f"{len(r['files'])} filled cop{'ies' if len(r['files']) != 1 else 'y'} "
                                          f"in {os.path.basename(out_dir)}", [r["files"][0] if r["files"] else
                                                                              out_dir]),
                 self.save_fill, busy="Filling…", determinate=True, path=self.path, table=table, out_dir=out_dir,
                 name_column=name_col.currentData(), flatten=flat.isChecked(), password=self.password)

    # ------------------------------------------------------------------ make
    def _may_change(self) -> bool:
        """Making boxes changes the PDF: a protected one needs the right to change it (its owner password)."""
        prot = getattr(self.doc, "_udp_protection", None) if self.doc else None
        if not prot or prot.get("owner"):
            return True
        bits = pt._NEEDS["modify"][0]
        if (self.doc.permissions & bits) == bits:
            return True
        self.result.fail("The author of this PDF doesn't allow changing it – boxes can be added with its "
                         "permissions (owner) password (Close, then open it again and type that password).")
        return False

    def _pick_kind(self, kind: str, on: bool):
        if on:
            for k, b in self.kind_buttons.items():
                if k != kind:
                    b.blockSignals(True)
                    b.setChecked(False)
                    b.blockSignals(False)
        any_on = any(b.isChecked() for b in self.kind_buttons.values())
        self.view.canvas.mode = "draw" if any_on else "click"

    def _kind(self) -> str:
        return next((k for k, b in self.kind_buttons.items() if b.isChecked()), "")

    def _drawn(self, r):
        kind = self._kind()
        if not self.doc or not kind or not self._may_change():
            return
        page = self.doc[self.view.pno]
        words = page.get_text("words")
        guess = (pf._label_right(words, fitz.Rect(r)) if kind == "check" else "") or \
            pf._label_left(words, fitz.Rect(r))
        dlg = FieldDialog(self, kind, guess)
        if dlg.exec() != QDialog.Accepted:
            return
        name, choices, req = dlg.values()
        try:
            got = pf.add_field(self.doc, self.view.pno, tuple(r), kind, name, choices, req)
        except pt.PdfError as e:
            QMessageBox.warning(self, "Forms", str(e))
            return
        self.dirty = True
        self.view.refresh()
        self._refresh_list(select=got)
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"Added “{got}”. Drag another, or Save the form.")

    def _find_blanks(self):
        if not self.doc:
            self.result.fail("Choose a PDF first.")
            return
        if not self._may_change():
            return
        found = pf.find_blanks(self.doc)
        if not found:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("No blanks found – drag the boxes on the page yourself.")
            return
        names = pf.add_found(self.doc, found)
        self.dirty = True
        self.view.refresh()
        self._refresh_list()
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"Added {len(names)} box{'es' if len(names) != 1 else ''} – check them on the "
                                "pages; Delete the wrong ones, Rename to change a name.")

    def _refresh_list(self, select: str = ""):
        self.flist.blockSignals(True)
        self.flist.clear()
        self.form_fields = pf.fields(self.doc) if self.doc else []
        for f in self.form_fields:
            it = QListWidgetItem(f"p. {f.page + 1} · {pf.KINDS.get(f.kind, ('', f.kind))[1]} · {f.name}"
                                 + (" *" if f.required else ""))
            it.setData(Qt.UserRole, f.name)
            self.flist.addItem(it)
            if f.name == select:
                self.flist.setCurrentItem(it)
        self.flist.blockSignals(False)
        self._overlays(highlight=select)

    def _selected_name(self) -> str:
        it = self.flist.currentItem()
        return it.data(Qt.UserRole) if it else ""

    def _select_field(self):
        name = self._selected_name()
        if name:
            self._show_field(name)

    def _rename(self):
        name = self._selected_name()
        if not name or not self.doc:
            return
        new, ok = QInputDialog.getText(self, "Rename", "New name:", text=name)
        new = (new or "").strip()
        if not ok or not new or new == name:
            return
        if any(f.name == new for f in self.form_fields):
            QMessageBox.information(self, "Forms", f"There is already a box called “{new}”.")
            return
        for page in self.doc:
            for w in page.widgets():
                if w.field_name == name:
                    if w.field_type == fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                        kind, parent = self.doc.xref_get_key(w.xref, "Parent")
                        if kind == "xref":
                            self.doc.xref_set_key(int(parent.split()[0]), "T", fitz.get_pdf_str(new))
                            continue
                    w.field_name = new
                    w.update()
        self.dirty = True
        self._refresh_list(select=new)

    def _remove(self):
        name = self._selected_name()
        if name and self.doc:
            pf.remove_field(self.doc, name)
            self.dirty = True
            self.view.refresh()
            self._refresh_list()

    def _save_form(self):
        if not self.doc:
            self.result.fail("Choose a PDF first.")
            return
        out = self.default_out(self.path, "_form")
        try:
            pt.save(self.doc, out, garbage=3, deflate=True)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't save: {e}")
            return
        self.dirty = False
        try:                                             # continue with the saved form (Fill in shows its boxes)
            new = pt.open_pdf(out, self.password)
        except pt.PdfError as e:
            self.result.fail(str(e))
            return
        self.doc.close()
        self.doc, self.path = new, out
        self.file.accept(out)
        self.view.set_doc(new, self.view.pno)
        all_ = pf.fields(new)
        n = sum(1 for f in all_ if f.kind not in ("signature", "button"))
        signs = sum(1 for f in all_ if f.kind == "signature")
        self._load_fields()
        self._refresh_list()
        self.result.done(f"Saved {os.path.basename(out)} – {n} box{'es' if n != 1 else ''} to fill in"
                         + (f", {signs} place{'s' if signs != 1 else ''} to sign" if signs else ""), [out])

    def _overlays(self, highlight: str = ""):
        c = self.view.canvas
        c.overlays = []
        if self.doc and self.panes.currentIndex() == 1 or highlight:
            for f in self.form_fields:
                boxes = f.boxes or [(f.page, f.rect, "")]
                for pno, r, _c in boxes:
                    if pno != self.view.pno:
                        continue
                    hot = f.name == highlight
                    c.overlays.append((r, QColor(79, 140, 255, 70 if hot else 25),
                                       QColor(theme.MARK) if hot else QColor(79, 140, 255, 140)))
        c.update()


# ============================================================================ sign
class CertDialog(QDialog):
    """Make my own certificate."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Make my own signing certificate")
        f = QFormLayout(self)
        f.addRow(_hint("A self-made certificate signs exactly like a bought one, and shows that the file hasn't "
                       "changed – but only people who trust it (you send them your .cer file) see it as trusted. "
                       "Government and bank portals need a certificate from a certifying authority (in India, a "
                       "DSC – usually on a USB token)."))
        self.name = QLineEdit(placeholderText="Your name, as people should see it")
        self.email = QLineEdit(placeholderText="optional")
        self.org = QLineEdit(placeholderText="optional – company or office")
        self.country = QLineEdit("IN")
        self.country.setMaxLength(2)
        self.years = QSpinBox(minimum=1, maximum=20, value=5, suffix=" years")
        self.pw1 = QLineEdit(echoMode=QLineEdit.Password, placeholderText="at least 6 characters")
        self.pw2 = QLineEdit(echoMode=QLineEdit.Password)
        f.addRow("Name", self.name)
        f.addRow("Email", self.email)
        f.addRow("Organisation", self.org)
        f.addRow("Country", self.country)
        f.addRow("Valid for", self.years)
        f.addRow("Password", self.pw1)
        f.addRow("Again", self.pw2)
        f.addRow(_hint("The password protects the certificate; it is asked each time you sign and is never "
                       "stored. Forgotten = make a new certificate."))
        self.err = QLabel("", styleSheet=f"color:{theme.ERR}")
        f.addRow(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Make it")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.made = ""

    def _ok(self):
        if self.pw1.text() != self.pw2.text():
            self.err.setText("The two passwords are different.")
            return
        try:
            self.made = ps.make_certificate(self.name.text(), self.pw1.text(), self.email.text(), self.org.text(),
                                            self.country.text().strip(), self.years.value())
        except pt.PdfError as e:
            self.err.setText(str(e))
            return
        self.accept()


class TokenDialog(QDialog):
    """Choose a certificate on a USB token."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Sign with a USB token")
        f = QFormLayout(self)
        f.addRow(_hint("Plug in the token. Its driver (a PKCS#11 .dll) comes with the token's own software – "
                       "for example eps2003csp11v2.dll for ePass2003, eTPKCS11.dll for eToken."))
        self.driver = QComboBox()
        for label, p in ps.find_token_drivers():
            self.driver.addItem(f"{label} – {os.path.basename(p)}", p)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.driver, 1)
        row.addWidget(browse)
        f.addRow("Driver", row)
        find = QPushButton(theme.icon("magnify"), "Find its certificates")
        find.clicked.connect(self._find)
        f.addRow("", find)
        self.certs = QListWidget()
        self.certs.setMinimumHeight(110)
        f.addRow("Certificate", self.certs)
        self.err = QLabel("", wordWrap=True, styleSheet=f"color:{theme.ERR}")
        f.addRow(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.chosen: tuple | None = None
        if self.driver.count() == 0:
            self.err.setText("No token driver found on this PC – Browse… to its .dll (installed with the token's "
                             "software).")

    def _browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "The token's PKCS#11 driver", "C:\\Windows\\System32"
                                           if os.name == "nt" else "/usr/lib", "Drivers (*.dll *.so);;All files (*)")
        if p:
            self.driver.addItem(os.path.basename(p), p)
            self.driver.setCurrentIndex(self.driver.count() - 1)

    def _find(self):
        self.certs.clear()
        self.err.setText("")
        lib = self.driver.currentData()
        if not lib:
            self.err.setText("Choose the token's driver first.")
            return
        try:
            found = ps.token_certificates(lib)
        except pt.PdfError as e:
            self.err.setText(str(e))
            return
        for tc in found:
            it = QListWidgetItem(f"{tc.info.line()}  [{tc.token}]")
            it.setData(Qt.UserRole, (lib, tc.token, tc.cert_id, tc.info.name))
            self.certs.addItem(it)
        if found:
            self.certs.setCurrentRow(0)
        else:
            self.err.setText("The token has no certificate.")

    def _ok(self):
        it = self.certs.currentItem()
        if not it:
            self.err.setText("Find and choose a certificate first.")
            return
        self.chosen = it.data(Qt.UserRole)
        self.accept()


class CertPicker(QWidget):
    """Which certificate signs: own .pfx files, a USB token, or add / make one – with its password / PIN.
    Shared by Sign digitally and Batch."""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.box = QComboBox()
        self.box.setMinimumWidth(220)
        self.box.activated.connect(self._activated)
        self.secret = QLineEdit(echoMode=QLineEdit.Password)
        self.secret.setPlaceholderText("Certificate password")
        f = QFormLayout(self)
        f.setContentsMargins(0, 0, 0, 0)
        f.addRow("Sign with", self.box)
        self.secret_l = QLabel("Password")
        f.addRow(self.secret_l, self.secret)
        self.tokens: list[tuple] = []
        self.reload()

    def reload(self, select: str = ""):
        want = select or self.s.sign_with
        self.box.blockSignals(True)
        self.box.clear()
        for c in ps.my_certificates():
            self.box.addItem(theme.icon("certificate-outline"), c.line(), c.path)
        for lib, token, cid, name in self.tokens:
            self.box.addItem(theme.icon("usb-flash-drive-outline"), f"{name} – USB token {token}",
                             f"token:{lib}|{token}|{cid}")
        if want.startswith("token:") and self.box.findData(want) < 0:
            lib, token, cid = (want[6:].split("|") + ["", "", ""])[:3]
            self.box.addItem(theme.icon("usb-flash-drive-outline"), f"USB token {token}", want)
        self.box.insertSeparator(self.box.count())
        self.box.addItem(theme.icon("plus"), "Make my own certificate…", "@make")
        self.box.addItem(theme.icon("file-certificate-outline"), "Add a .pfx / .p12 file…", "@add")
        self.box.addItem(theme.icon("usb-flash-drive-outline"), "Use a USB token (DSC)…", "@token")
        i = self.box.findData(want)
        self.box.setCurrentIndex(i if i >= 0 else 0)
        self.box.blockSignals(False)
        self._look()

    def _look(self):
        token = (self.box.currentData() or "").startswith("token:")
        self.secret_l.setText("Token PIN" if token else "Password")
        self.secret.setPlaceholderText("The token's PIN (careful – wrong PINs lock it)" if token else
                                       "Certificate password")

    def _activated(self, _i):
        d = self.box.currentData() or ""
        if d == "@make":
            dlg = CertDialog(self)
            self.reload(dlg.made if dlg.exec() == QDialog.Accepted else "")
        elif d == "@add":
            p, _ = QFileDialog.getOpenFileName(self, "A certificate with its private key", last_folder(),
                                               "Certificates (*.pfx *.p12);;All files (*)")
            done = ""
            if p:
                pw, ok = QInputDialog.getText(self, "Certificate password", f"Password of {os.path.basename(p)}:",
                                              QLineEdit.Password)
                if ok:
                    try:
                        done = ps.add_certificate(p, pw)
                    except pt.PdfError as e:
                        QMessageBox.warning(self, "Certificate", str(e))
            self.reload(done)
        elif d == "@token":
            dlg = TokenDialog(self)
            if dlg.exec() == QDialog.Accepted and dlg.chosen:
                self.tokens = [t for t in self.tokens if t[:3] != dlg.chosen[:3]] + [dlg.chosen]
                lib, token, cid, _n = dlg.chosen
                self.reload(f"token:{lib}|{token}|{cid}")
            else:
                self.reload()
        else:
            self._look()

    def spec(self) -> dict | None:
        """The signer for pdf_sign.sign – None (and a message box) when something is missing."""
        d = self.box.currentData() or ""
        if not d or d.startswith("@"):                       # 30 Dec 2026: before, a message; now the next step itself:
            if self.box.count() > 3 and not self.box.itemData(0):        # none on this PC yet → the window that makes one
                self.box.setCurrentIndex(self.box.findData("@make"))
                self._activated(0)
            else:
                self.box.showPopup()
            return None
        if not self.secret.text():
            from PySide6.QtWidgets import QToolTip
            self.secret.setFocus()
            QToolTip.showText(self.secret.mapToGlobal(self.secret.rect().bottomLeft()), "Type the token's PIN" if
                              d.startswith("token:") else "Type the certificate's password", self.secret)
            return None
        self.s.sign_with = d
        if d.startswith("token:"):
            lib, token, cid = (d[6:].split("|") + ["", "", ""])[:3]
            return {"kind": "pkcs11", "lib": lib, "token": token, "cert_id": cid, "pin": self.secret.text()}
        return {"kind": "pfx", "path": d, "password": self.secret.text()}


class SignTool(Tool):
    key = "sign"

    def __init__(self, page):
        super().__init__(page)
        self.doc = None
        self.path, self.password = "", ""
        self.box = None                                   # (page, rect) where the stamp goes
        self.file = FileField()
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.view = PdfView()
        self.view.canvas.rect_drawn.connect(self._drawn)
        self.view.canvas.rect_moved.connect(self._drawn)
        self.view.page_changed.connect(lambda _p: self._overlays())
        # signatures already in the file
        self.sigs = QListWidget()
        self.sigs.setMaximumHeight(120)
        self.sigs.setWordWrap(True)
        trust = QPushButton(theme.icon("shield-check-outline"), "Trust a certificate…")
        trust.setToolTip("Trust a certificate")
        trust.clicked.connect(self._trust)
        g1 = QGroupBox("Signatures in this PDF")
        v1 = QVBoxLayout(g1)
        v1.addWidget(self.sigs)
        v1.addWidget(trust, 0, Qt.AlignLeft)
        # signing
        self.picker = CertPicker(self.s)
        self.where_draw = QRadioButton("A box I drag on the page")
        self.where_field = QRadioButton("The form's own place:")
        self.where_none = QRadioButton("No visible stamp")
        self.where_draw.setChecked(True)
        self.fields_box = QComboBox()
        self.places: dict = {}
        self.fields_box.currentIndexChanged.connect(lambda _i: self._where())
        for b in (self.where_draw, self.where_field, self.where_none):
            b.toggled.connect(lambda _on: self._where())
        self.reason = QLineEdit(self.s.sign_reason, placeholderText="e.g. I agree / Approved")
        self.location = QLineEdit(self.s.sign_location, placeholderText="e.g. Kolkata")
        self.picture = FileField("A picture of your handwritten signature (optional)", PICTURE_FILTER,
                                 closable=True)
        self.picture.set(self.s.sign_picture, emit=False)
        self.picture.closed.connect(self.picture.clear)
        self.lock = QComboBox()
        self.lock.addItem("Don't lock (others can sign too)", "")
        self.lock.addItem("Lock – only filling in and signing allowed", "forms")
        self.lock.addItem("Lock – no changes at all", "all")
        self.stamp_time = QCheckBox("Time stamp from a free server (online – DigiCert)")
        self.stamp_time.setToolTip("Time stamp")
        self.go = QPushButton(theme.icon("draw-pen", "ON_ACCENT"), "Sign && save", objectName="primary")
        self.go.clicked.connect(self._sign)
        g2 = QGroupBox("Sign it")
        f = QFormLayout(g2)
        f.addRow(self.picker)
        wl = QVBoxLayout()
        wl.addWidget(self.where_draw)
        fr = QHBoxLayout()
        fr.addWidget(self.where_field)
        fr.addWidget(self.fields_box, 1)
        wl.addLayout(fr)
        wl.addWidget(self.where_none)
        f.addRow("Stamp", wl)
        f.addRow("Reason", self.reason)
        f.addRow("Place", self.location)
        f.addRow("Picture", self.picture)
        f.addRow("After", self.lock)
        f.addRow("", self.stamp_time)
        f.addRow(self.go)
        right = QVBoxLayout()
        right.addWidget(g1)
        right.addWidget(g2)
        right.addStretch()
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(360)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(rw)
        sc.setMinimumWidth(380)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(sc)
        split.setStretchFactor(0, 1)
        split.setSizes([640, 440])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(split, 1)
        lay.addWidget(self.result)
        if not ps.available():
            self.go.setEnabled(False)
            self.result.fail("Digital signatures need the pyHanko package – run setup.bat again.")

    def open_path(self, path):
        if not path or (path == self.path and self.doc):
            return
        if not os.path.isfile(path):
            self.file.restore()
            return
        doc, pw = open_with_password(self, path)
        if doc is None:
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path = doc, pw, path
        self.file.accept(path)
        self.view.set_doc(doc, max(0, doc.page_count - 1))
        self.box = None
        self.result.clear()
        self.fields_box.clear()
        self.places = {}
        for name, pno, r in ps.empty_signature_fields(path, pw):
            self.fields_box.addItem(f"{name} (page {pno + 1})", name)
            self.places[name] = (pno, r)
        self.where_field.setEnabled(self.fields_box.count() > 0)
        self.fields_box.setEnabled(self.fields_box.count() > 0)
        if self.fields_box.count():
            self.where_field.setChecked(True)
        else:
            self.where_draw.setChecked(True)
        self._where()
        self._check()

    def close_file(self):
        if self.doc:
            self.doc.close()
        self.doc, self.path, self.password, self.box = None, "", "", None
        self.file.clear()
        self.view.set_doc(None)
        self.sigs.clear()
        self.fields_box.clear()
        self.result.clear()

    def _check(self, then=None):
        """List the signatures in the file (checked in the helper process)."""
        self.sigs.clear()
        if not self.path or not ps.signed_count(self.path, self.password):
            self.sigs.addItem("Not signed yet.")
            return
        self.sigs.addItem("Checking…")
        path = self.path

        def done(res):
            if path != self.path:
                return
            self.sigs.clear()
            for c in res:
                it = QListWidgetItem(theme.icon({"ok": "check-decagram", "unknown": "help-circle-outline",
                                                 "changed": "alert-outline", "bad": "close-octagon-outline"}
                                                [c.verdict], {"ok": theme.OK, "bad": theme.ERR}.get(c.verdict,
                                                                                                    "#e0a030")),
                                     c.summary())
                tip = [f"Signer: {c.signer}" + (f" <{c.email}>" if c.email else ""),
                       f"Certificate from: {c.issuer or '?'}" + (" (self-made)" if c.self_signed else "")]
                if c.reason:
                    tip.append(f"Reason: {c.reason}")
                if c.location:
                    tip.append(f"Place: {c.location}")
                tip.append("Time stamp from a server" if c.timestamped else "Time as the signer's PC said")
                it.setToolTip("\n".join(tip))
                self.sigs.addItem(it)
            if then:
                then(res)

        def bad(msg):
            self.sigs.clear()
            self.sigs.addItem(f"Couldn't check: {msg}")
        run_in_thread(lambda: pdf_jobs.run("verify", path=path, password=self.password), done, bad)

    def _trust(self):
        p, _ = QFileDialog.getOpenFileName(self, "Their certificate", last_folder(),
                                           "Certificates (*.cer *.crt *.pem *.der);;All files (*)")
        if not p:
            return
        try:
            info = ps.trust_certificate(p)
        except pt.PdfError as e:
            QMessageBox.warning(self, "Trust", str(e))
            return
        QMessageBox.information(self, "Trust", f"Signatures by {info.line()} now show as trusted here.")
        self._check()

    def _where(self):
        draw = self.where_draw.isChecked()
        self.view.canvas.mode = "draw" if draw else "click"
        self.view.canvas.movable = draw
        self._overlays()

    def _drawn(self, r):
        if self.doc and self.where_draw.isChecked():
            self.box = (self.view.pno, tuple(r))
            self._overlays()

    def _overlays(self):
        c = self.view.canvas
        c.selected = None
        c.overlays = []
        if self.box and self.box[0] == self.view.pno and self.where_draw.isChecked():
            c.selected = fitz.Rect(self.box[1])
        elif self.where_field.isChecked():                # the form's own place, outlined
            place = self.places.get(self.fields_box.currentData())
            if place:
                if place[0] != self.view.pno and self.doc:
                    self.view.go(place[0])
                if place[0] == self.view.pno:
                    c.overlays = [(place[1], QColor(79, 140, 255, 40), QColor(theme.MARK))]
        c.update()

    def _sign(self):
        if not self.doc:
            self.result.fail("Choose a PDF first.")
            return
        rect, page, field = None, 0, ""
        if self.where_draw.isChecked():
            if not self.box:
                self.result.fail("Drag a box on the page where the stamp goes (or choose No visible stamp).")
                return
            page, rect = self.box
        elif self.where_field.isChecked():
            field = self.fields_box.currentData() or ""
        spec = self.picker.spec()
        if spec is None:
            return
        self.s.sign_reason, self.s.sign_location, self.s.sign_picture = (self.reason.text().strip(),
                                                                         self.location.text().strip(),
                                                                         self.picture.path)
        try:
            save_settings(self.s)
        except Exception:  # noqa: BLE001
            pass
        out = self.default_out(self.path, "_signed")

        def text(r):
            extra = (" – the copy has no password: a protected PDF can't stay protected when it is signed"
                     if r.get("protection_removed") else "")
            return f"Signed by {r['signer']} – saved {os.path.basename(r['out'])}{extra}", [r["out"]]
        self.job("sign", text, self.go, busy="Signing…", path=self.path, out=out, signer=spec, page=page,
                 rect=rect, field_name=field, reason=self.reason.text().strip(),
                 location=self.location.text().strip(), picture=self.picture.path,
                 visible=not self.where_none.isChecked(), lock=self.lock.currentData(),
                 timestamp_url=ps.TIMESTAMP_SERVERS[0] if self.stamp_time.isChecked() else "",
                 password=self.password)
        self.picker.secret.clear()                        # (never kept)


# ============================================================================ batch
class BatchTool(Tool):
    key = "batch"

    def __init__(self, page):
        super().__init__(page)
        self.items: list[pb.Item] = []
        self.stop_ev: threading.Event | None = None
        self.out_auto = True
        self.src = FileField("A folder with the files (or drop files here)…", mode="folder", closable=True)
        self.src.changed.connect(lambda _p: self._auto_out())
        self.src.closed.connect(lambda: (self.src.clear(), self._auto_out()))
        self.files: list[str] = []                         # files dropped (instead of a folder)
        self.sub = QCheckBox("Subfolders too")
        self.sub.setChecked(True)
        self.action = QComboBox()
        for k, (label, *_r) in pb.ACTIONS.items():
            self.action.addItem(label, k)
        self.action.currentIndexChanged.connect(self._action_changed)
        # Phase 112: a saved sequence (several actions, one click) instead of one action
        self.sequence: dict | None = None
        self.seq_b = QToolButton()
        self.seq_b.setText("Sequences")
        self.seq_b.setIcon(theme.icon("playlist-play"))
        self.seq_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.seq_b.setPopupMode(QToolButton.InstantPopup)
        self.seq_b.setToolTip("Several actions in one click")
        self.seq_m = QMenu(self.seq_b)
        self.seq_m.aboutToShow.connect(self._fill_seq_menu)
        self.seq_b.setMenu(self.seq_m)
        self.seq_note = QLabel("", objectName="hint", wordWrap=True)
        self.seq_note.hide()
        from .style_bar import EmptyHint, FitStack
        self.opts = FitStack()                     # (Phase 101: as tall as the option chosen – no empty gap)
        self.pages: dict[str, QWidget] = {}
        for k in pb.ACTIONS:
            w = self._options(k)
            self.pages[k] = w
            self.opts.addWidget(w)
        self.out = FileField("Save the results into…", mode="folder", closable=False)
        self.out.changed.connect(lambda _p: setattr(self, "out_auto", False))
        self.locked_pw = QLineEdit(echoMode=QLineEdit.Password, placeholderText="only if some files have one")
        self.signed_too = QCheckBox("Signed files too (their signatures will no longer be valid)")
        self.skip_done = QCheckBox("Skip files already done (the result is there)")
        self.skip_done.setChecked(True)
        self.go = QPushButton(theme.icon("play", "ON_ACCENT"), "Start", objectName="primary")
        self.go.clicked.connect(self._start)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.setEnabled(False)
        self.stop_b.clicked.connect(self._stop)
        self.csv_b = QPushButton(theme.icon("file-delimited-outline"), "Save report…")
        self.csv_b.setEnabled(False)
        self.csv_b.clicked.connect(self._csv)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["File", "Result", "Details"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.cellDoubleClicked.connect(self._open_row)
        EmptyHint.install(self.table, "Choose a folder (or drop files here) and press Start – each file's result "
                                      "shows here.")
        self.bar = QProgressBar()
        self.bar.hide()
        f = QFormLayout()
        srow = QHBoxLayout()
        srow.addWidget(self.src, 1)
        srow.addWidget(self.sub)
        f.addRow("Files", srow)
        do_row = QHBoxLayout()
        do_row.addWidget(self.action, 1)
        do_row.addWidget(self.seq_b)
        f.addRow("Do", do_row)
        f.addRow("", self.seq_note)
        f.addRow("", self.opts)
        f.addRow("Save into", self.out)
        f.addRow("Password", self.locked_pw)
        f.addRow("", self.signed_too)
        f.addRow("", self.skip_done)
        btns = QHBoxLayout()
        btns.addWidget(self.csv_b)
        btns.addStretch()
        btns.addWidget(self.stop_b)
        btns.addWidget(self.go)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addLayout(f)
        lay.addLayout(btns)
        lay.addWidget(self.bar)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.result)
        self.setAcceptDrops(True)
        self._action_changed()

    # ------------------------------------------------------------------ options per job
    def _options(self, k: str) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        c = w.c = {}
        if k == "compress":
            c["level"] = QComboBox()
            for key, (label, _d, _q) in pt.COMPRESS_LEVELS.items():
                c["level"].addItem(label, key)
            c["level"].setCurrentIndex(1)
            c["grayscale"] = QCheckBox("Black && white")
            f.addRow("Quality", c["level"])
            f.addRow("", c["grayscale"])
        elif k == "protect":
            c["open_password"] = QLineEdit(echoMode=QLineEdit.Password, placeholderText="needed to open each file")
            c["again"] = QLineEdit(echoMode=QLineEdit.Password)
            c["no_copy"] = QCheckBox("Stop copying and editing")
            c["no_copy"].setChecked(True)
            c["no_print"] = QCheckBox("Stop printing")
            f.addRow("Open password", c["open_password"])
            f.addRow("Again", c["again"])
            f.addRow("", c["no_copy"])
            f.addRow("", c["no_print"])
        elif k == "unprotect":
            f.addRow(_hint("Type the files' password in Password below (the same one for all of them)."))
        elif k == "numbers":
            c["where"] = QComboBox()
            for key, label in pt.NUMBER_SPOTS.items():
                c["where"].addItem(label, key)
            c["fmt"] = QComboBox()
            for key, label in pt.NUMBER_FORMATS.items():
                c["fmt"].addItem(label, key)
            c["start"] = QSpinBox(minimum=0, maximum=99999, value=1)
            c["size"] = QSpinBox(minimum=6, maximum=36, value=10, suffix=" pt")
            c["skip_first"] = QCheckBox("Not on the first page (a cover)")
            f.addRow("Where", c["where"])
            f.addRow("Looks like", c["fmt"])
            f.addRow("First number", c["start"])
            f.addRow("Size", c["size"])
            f.addRow("", c["skip_first"])
        elif k == "watermark":
            c["text"] = QLineEdit("DRAFT", placeholderText="e.g. DRAFT, COPY, CONFIDENTIAL")
            c["angle"] = QComboBox()
            for label, v in (("Diagonal", 45), ("Across", 0), ("Up the side", 90)):
                c["angle"].addItem(label, v)
            c["opacity"] = QSpinBox(minimum=5, maximum=100, value=25, suffix=" % strong")
            c["size"] = QSpinBox(minimum=12, maximum=200, value=60, suffix=" pt")
            c["color"] = QComboBox()
            for label, v in (("Red", "#c0392b"), ("Grey", "#7f8c8d"), ("Blue", "#2c5aa0"), ("Black", "#000000")):
                c["color"].addItem(label, v)
            f.addRow("Text", c["text"])
            f.addRow("Direction", c["angle"])
            f.addRow("Strength", c["opacity"])
            f.addRow("Size", c["size"])
            f.addRow("Colour", c["color"])
        elif k == "rotate":
            c["angle"] = QComboBox()
            for label, v in (("A quarter turn right", 90), ("Upside down", 180), ("A quarter turn left", 270)):
                c["angle"].addItem(label, v)
            f.addRow("Turn", c["angle"])
        elif k == "booklet":
            c["paper"] = QComboBox()
            for key, label in pt.BOOKLET_PAPER.items():
                c["paper"].addItem(label, key)
            c["sheets_per_booklet"] = QSpinBox(minimum=0, maximum=50, value=0, specialValueText="One booklet")
            c["sheets_per_booklet"].setSuffix(" sheets each")
            c["sheets_per_booklet"].setToolTip("One booklet")
            f.addRow("Paper", c["paper"])
            f.addRow("Split into", c["sheets_per_booklet"])
            f.addRow(_hint("Print the result two-sided, flipping on the short edge, then fold the stack in the "
                           "middle."))
        elif k == "sign":
            c["picker"] = CertPicker(self.s)
            c["stamp"] = QComboBox()
            for key, label in pb.STAMP_PLACES.items():
                c["stamp"].addItem(label, key)
            c["reason"] = QLineEdit(self.s.sign_reason)
            c["location"] = QLineEdit(self.s.sign_location)
            f.addRow(c["picker"])
            f.addRow("Stamp", c["stamp"])
            f.addRow("Reason", c["reason"])
            f.addRow("Place", c["location"])
        elif k == "ocr":
            c["languages"] = QLineEdit("eng", placeholderText="eng, ben, hin …")
            c["languages"].setToolTip("OCR languages")
            f.addRow("Languages", c["languages"])
        elif k == "to_images":
            c["dpi"] = QSpinBox(minimum=50, maximum=600, value=150, suffix=" dpi")
            f.addRow("Sharpness", c["dpi"])
            f.addRow(_hint("Each PDF gets a folder of its own with a picture per page."))
        elif k == "to_pdf":
            f.addRow(_hint("Pictures, Word, Excel, PowerPoint (with Office or LibreOffice), web pages, EPUB, text → "
                           "a PDF each."))
        elif k == "flatten":
            f.addRow(_hint("Typed answers and comments become part of the page; nothing can be changed."))
        else:
            f.addRow(_hint(""))
        return w

    def _action_changed(self, _i=0):
        k = self.action.currentData()
        self.opts.setCurrentWidget(self.pages[k])
        self.signed_too.setVisible(sq.changes_pdf(self.sequence["steps"]) if self.sequence else pb.ACTIONS[k][3])
        self._auto_out()

    def _auto_out(self):
        if not self.out_auto:
            return
        base = self.src.path or (os.path.dirname(self.files[0]) if self.files else "")
        if base and self.sequence:
            self.out.set(sq.default_out_dir(base, self.sequence["name"]), emit=False)
        elif base:
            self.out.set(pb.default_out_dir(base, self.action.currentData()), emit=False)
        else:
            self.out.clear()

    def open_path(self, path: str):
        if os.path.isdir(path):
            self.files = []
            self.src.set(path)
        elif os.path.isfile(path):
            self._drop_files([path])

    def _drop_files(self, paths: list[str]):
        folders = [p for p in paths if os.path.isdir(p)]
        if len(folders) == 1 and len(paths) == 1:
            self.open_path(folders[0])
            return
        self.files = [p for p in paths if os.path.exists(p)]
        self.src.clear()
        self.src.edit.setPlaceholderText(f"{len(self.files)} file{'s' if len(self.files) != 1 else ''} dropped – "
                                         "or choose a folder…")
        self._auto_out()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._drop_files(paths)

    # ------------------------------------------------------------------ Phase 112: sequences
    def _fill_seq_menu(self):
        m = self.seq_m
        m.clear()
        for s in sq.all_sequences():
            a = m.addAction(s["name"], lambda s=s: self.use_sequence(s))
            a.setCheckable(True)
            a.setChecked(bool(self.sequence) and self.sequence["name"].lower() == s["name"].lower())
            a.setToolTip(sq.describe(s["steps"]))
        m.addSeparator()
        m.addAction(theme.icon("pencil-outline"), "Make or change sequences…", self.edit_sequences)
        back = m.addAction("Back to one action", lambda: self.use_sequence(None))
        back.setEnabled(self.sequence is not None)

    def edit_sequences(self):
        from .pdf_sequence_ui import SequenceDialog
        dlg = SequenceDialog(self, self.s, self.sequence["name"] if self.sequence else "")
        dlg.exec()
        if dlg.chosen:
            self.use_sequence(dlg.chosen)
        elif self.sequence:                                       # (it may have been changed or deleted there)
            now = sq.find(self.sequence["name"])
            self.use_sequence(now)

    def use_sequence(self, seq: dict | None):
        """Run this saved sequence (None: one action again)."""
        self.sequence = {"name": seq["name"], "steps": [dict(x) for x in seq["steps"]]} if seq else None
        on = self.sequence is not None
        self.action.setVisible(not on)
        self.opts.setVisible(not on)
        self.seq_note.setVisible(on)
        if on:
            self.seq_note.setText(f"<b>{self.sequence['name']}</b>: {sq.describe(self.sequence['steps'])}")
        self.seq_b.setText(self.sequence["name"] if on else "Sequences")
        self._action_changed()

    def _sequence_options(self) -> dict | None:
        """The run's options for a sequence – asking for the passwords it needs (they are never saved)."""
        o: dict = {"allow_signed": self.signed_too.isChecked()}
        if self.locked_pw.text():
            o["password"] = self.locked_pw.text()
        self._secrets = {}
        for i, key, lab in sq.needs_secrets(self.sequence["steps"]):
            pw = self._ask_password(f"Step {i + 1} – {lab}", "Password to lock the files with:")
            if pw is None:
                return None
            self._secrets.setdefault(i, {})[key] = pw
        return o

    def _ask_password(self, title: str, text: str) -> str | None:
        from PySide6.QtWidgets import QInputDialog
        while True:
            a, ok = QInputDialog.getText(self, title, text, QLineEdit.Password)
            if not ok:
                return None
            if not a:
                self.result.fail("Type a password (or leave this step out).")
                return None
            b, ok = QInputDialog.getText(self, title, "Again:", QLineEdit.Password)
            if not ok:
                return None
            if a == b:
                return a
            QMessageBox.warning(self, title, "The two passwords are different.")

    # ------------------------------------------------------------------ run
    def options(self) -> dict | None:
        k = self.action.currentData()
        c = self.pages[k].c
        o: dict = {}
        if k == "compress":
            o = {"level": c["level"].currentData(), "grayscale": c["grayscale"].isChecked()}
        elif k == "protect":
            if not c["open_password"].text():
                self.result.fail("Type the open password.")
                return None
            if c["open_password"].text() != c["again"].text():
                self.result.fail("The two passwords are different.")
                return None
            o = {"open_password": c["open_password"].text(), "allow_copy": not c["no_copy"].isChecked(),
                 "allow_edit": not c["no_copy"].isChecked(), "allow_print": not c["no_print"].isChecked()}
        elif k == "unprotect":
            if not self.locked_pw.text():
                self.result.fail("Type the files' password (Password).")
                return None
        elif k == "numbers":
            o = {"where": c["where"].currentData(), "fmt": c["fmt"].currentData(), "start": c["start"].value(),
                 "size": c["size"].value(), "skip_first": c["skip_first"].isChecked()}
        elif k == "watermark":
            if not c["text"].text().strip():
                self.result.fail("Type the watermark text.")
                return None
            o = {"text": c["text"].text().strip(), "angle": c["angle"].currentData(),
                 "opacity": c["opacity"].value() / 100, "size": c["size"].value(), "color": c["color"].currentData()}
        elif k == "rotate":
            o = {"angle": c["angle"].currentData()}
        elif k == "booklet":
            o = {"paper": c["paper"].currentData(), "sheets_per_booklet": c["sheets_per_booklet"].value()}
        elif k == "sign":
            spec = c["picker"].spec()
            if spec is None:
                return None
            o = {"signer": spec, "stamp": c["stamp"].currentData(), "reason": c["reason"].text().strip(),
                 "location": c["location"].text().strip(), "picture": self.s.sign_picture}
        elif k == "ocr":
            import re
            langs = [x for x in re.split(r"[+,\s]+", c["languages"].text().strip()) if x]
            from .. import config
            o = {"languages": langs or ["eng"], "engine": getattr(config.load(), "ocr_engine", "auto")}
        elif k == "to_images":
            o = {"dpi": c["dpi"].value()}
        if self.locked_pw.text():
            o["password"] = self.locked_pw.text()
        o["allow_signed"] = self.signed_too.isChecked()
        return o

    def _start(self):
        k = self.action.currentData()
        seq = self.sequence                                  # (Phase 112)
        sources = [self.src.path] if self.src.path else list(self.files)
        if not sources or not all(os.path.exists(s) for s in sources):
            self.result.fail("Choose a folder (or drop files here) first.")
            return
        out_dir = self.out.path
        if not out_dir:
            self.result.fail("Choose where the results go.")
            return
        opts = self._sequence_options() if seq else self.options()
        if opts is None:
            return
        try:
            self.items = (sq.plan(sources, seq["steps"], out_dir, self.sub.isChecked(), self.skip_done.isChecked())
                          if seq else pb.plan(sources, k, out_dir, self.sub.isChecked(), self.skip_done.isChecked()))
        except Exception as e:  # noqa: BLE001
            self.result.fail(str(e))
            return
        todo = [it for it in self.items if it.status == "waiting"]
        if not self.items:
            first = seq["steps"][0]["action"] if seq else k
            kinds = "PDF files" if pb.ACTIONS[first][1] == "pdf" else "pictures or documents"
            self.result.fail(f"No {kinds} there" + (" (subfolders included)." if self.sub.isChecked() else
                                                   " – tick Subfolders too?"))
            return
        if not todo:
            self.result.done(f"Nothing to do – all {len(self.items)} are done already.", [out_dir])
            self._fill_table()
            return
        opts["out_root"] = out_dir
        self._fill_table()
        self.stop_ev = threading.Event()
        self.go.setEnabled(False)
        self.stop_b.setEnabled(True)
        self.csv_b.setEnabled(False)
        self.bar.setRange(0, len(todo) * 100)
        self.bar.setValue(0)
        self.bar.show()
        self.result.busy(f"0 of {len(todo)}…", determinate=False)
        self.result.prog.hide()
        stop = self.stop_ev
        secrets = dict(getattr(self, "_secrets", {})) if seq else {}

        def work():
            for n, it in enumerate(todo):
                if stop.is_set():
                    it.status, it.message = "stopped", "not started"
                    continue
                ui(lambda it=it, n=n: self._row(it, "working", f"{n + 1} of {len(todo)}"))

                def prog(frac, n=n):
                    ui(lambda: self.bar.setValue(int((n + max(0.0, min(1.0, frac))) * 100)))
                try:
                    if seq:
                        r = pdf_jobs.run("sequence_one", progress=prog, stop=stop, steps=seq["steps"], src=it.src,
                                         out=it.out, options=opts, secrets=secrets)
                    else:
                        r = pdf_jobs.run("batch_one", progress=prog, stop=stop, action=k, src=it.src, out=it.out,
                                         options=opts)
                    it.status, it.outputs = "done", r["outputs"]
                    it.before, it.after = r["before"], r["after"]
                    it.message = r.get("note") or (f"{human_size(it.before)} → {human_size(it.after)}"
                                                   if (k == "compress" and not seq) else "")
                except InterruptedError:
                    it.status, it.message = "stopped", "stopped while working – nothing kept"
                except Exception as e:  # noqa: BLE001
                    it.status, it.message = "failed", str(e) or e.__class__.__name__
                ui(lambda it=it, n=n: (self._row(it), self.bar.setValue((n + 1) * 100)))
            if stop.is_set():
                pb.leftovers(out_dir)
            return out_dir
        run_in_thread(work, self._finished, lambda msg: self._finished(out_dir, msg))

    def _stop(self):
        if self.stop_ev:
            self.stop_ev.set()
            self.stop_b.setEnabled(False)
            self.result.msg.setText("Stopping…")

    def _finished(self, out_dir, error: str = ""):
        self.go.setEnabled(True)
        self.stop_b.setEnabled(False)
        self.csv_b.setEnabled(bool(self.items))
        self.bar.hide()
        counts = {s: sum(1 for it in self.items if it.status == s) for s in ("done", "skipped", "failed", "stopped")}
        parts = [f"{counts['done']} done"] + [f"{counts[s]} {s}" for s in ("skipped", "failed", "stopped")
                                              if counts[s]]
        if k_saved := self._saved_bytes():
            parts.append(k_saved)
        text = " · ".join(parts) + (f" – {error}" if error else "")
        if counts["failed"] and not counts["done"]:
            self.result.fail(text + " (see the list for why)")
        else:
            self.result.done(text, [out_dir])
        if self.action.currentData() == "sign":
            self.pages["sign"].c["picker"].secret.clear()

    def _saved_bytes(self) -> str:
        if self.sequence:
            if not any(x["action"] == "compress" for x in self.sequence["steps"]):
                return ""
        elif self.action.currentData() != "compress":
            return ""
        b = sum(it.before for it in self.items if it.status == "done")
        a = sum(it.after for it in self.items if it.status == "done")
        return f"{human_size(b)} → {human_size(a)}" if b else ""

    def _fill_table(self):
        self.table.setRowCount(len(self.items))
        for i, it in enumerate(self.items):
            self.table.setItem(i, 0, QTableWidgetItem(it.rel))
            self._row(it)

    def _row(self, it: pb.Item, status: str = "", detail: str = ""):
        try:
            i = self.items.index(it)
        except ValueError:
            return
        st = status or it.status
        label = {"waiting": "Waiting", "working": "Working…", "done": "✓ Done", "skipped": "Skipped",
                 "failed": "✗ Failed", "stopped": "Stopped"}[st]
        a = QTableWidgetItem(label)
        a.setForeground(QColor({"done": theme.OK, "failed": theme.ERR}.get(st, theme.MUTED)))
        self.table.setItem(i, 1, a)
        d = QTableWidgetItem(detail or it.message)
        d.setToolTip(detail or it.message)
        self.table.setItem(i, 2, d)
        if st == "working":
            self.table.scrollToItem(a)

    def _open_row(self, row, _col):
        if 0 <= row < len(self.items) and self.items[row].outputs:
            from .files import show_in_folder
            show_in_folder(self, self.items[row].outputs[0])

    def _csv(self):
        p, _ = QFileDialog.getSaveFileName(self, "Save the report", os.path.join(self.out.path or last_folder(),
                                                                                  "report.csv"),
                                           "CSV (*.csv)")
        if p:
            try:
                pb.report_csv(self.items, p)
                self.result.done(f"Report saved: {os.path.basename(p)}", [p])
            except OSError as e:
                self.result.fail(f"Couldn't save the report: {e.strerror or e}")

    def busy(self) -> bool:
        return self.stop_ev is not None and not self.go.isEnabled()
