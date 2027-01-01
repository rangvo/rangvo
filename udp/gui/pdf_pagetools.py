"""Phase 79 – three PDF tools in the app's present look (forms, like Compress or Convert): **Crop & resize pages**
(crop, resize, page labels), **Headers, footers & Bates** (headers and footers, Bates numbers, a picture watermark, a
background) and **PDF/A & accessibility** (check, make an archive copy, check and fix accessibility). The work is
done by udp/pdf_pages.py in the PDF helper process."""
from __future__ import annotations

import os

import pymupdf as fitz
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QSpinBox, QTabWidget,
                               QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import pdf_pages as pp
from ..config import last_folder, remember_folder
from . import theme
from .bridge import run_in_thread
from .live_doc import on_open
from .pdf_page import PDF_FILTER, FileField, Tool, password_for

PICTURE_FILTER = "Pictures (*.png *.jpg *.jpeg *.bmp *.webp *.gif);;All files (*)"


def _hint(text: str) -> QLabel:
    return QLabel(text, objectName="hint", wordWrap=True)


def _go(text: str, icon: str) -> QPushButton:
    return QPushButton(theme.icon(icon, "ON_ACCENT"), text, objectName="primary")


def _tab(form: QFormLayout, *extra) -> QWidget:
    w = QWidget()
    v = QVBoxLayout(w)
    v.addLayout(form)
    for e in extra:
        if isinstance(e, QWidget):
            v.addWidget(e, 0, Qt.AlignRight if isinstance(e, QPushButton) else Qt.Alignment())
        else:
            v.addLayout(e)
    v.addStretch(1)
    return w


class _FileTool(Tool):
    """One PDF (in the top bar), a few tabs, a button on each; the results are new files next to the PDF."""

    def _start(self, tabs: QTabWidget):
        self.file = FileField()
        self.use_file(self.file, self._file_changed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        self.info = QLabel("", objectName="hint")
        lay.addWidget(self.info)
        # 30 Dec 2026: what is open in Edit is changed where it is open – one Undo there, no new file
        self.live_c = QCheckBox("Change the open PDF, no new file")
        self.live_c.setChecked(True)
        self.live_c.setToolTip("One Ctrl+Z in Edit takes it back")
        self.live_c.hide()
        lay.addWidget(self.live_c)
        self.show_b = QPushButton(theme.icon("file-document-edit-outline"), "Show it in Edit")
        self.show_b.setToolTip("See the change on the open page")
        self.show_b.clicked.connect(lambda: self.pg.show_tool("edit"))
        self.show_b.hide()
        self.result.row.insertWidget(1, self.show_b)
        self.result.extras.append(self.show_b)
        tabs.setUsesScrollButtons(False)
        lay.addWidget(tabs, 1)
        lay.addWidget(self.result)

    IN_PLACE = False                          # its jobs change pages (not: a copy of another kind)

    def open_path(self, path):
        self.file.set(path)

    def look(self, fn, default=None):
        """fn(document) – the open one as it is now, or the file's."""
        p = self.file.path
        s = self.open_doc(p)
        if s is not None:
            return fn(s.doc)
        try:
            d = fitz.open(p)
        except Exception:  # noqa: BLE001
            return default
        try:
            return fn(d) if not d.needs_pass else default
        except Exception:  # noqa: BLE001
            return default
        finally:
            d.close()

    def _file_changed(self, p):
        self.live_c.setVisible(bool(p) and self.IN_PLACE and self.open_doc(p) is not None)
        n = self.look(lambda d: d.page_count, 0) if p else 0
        self.info.setText(f"{n} page(s)" if n else "")

    def _live(self, files):
        return self.open_doc(files[0]) if self.IN_PLACE and self.live_c.isChecked() and len(files) == 1 else None

    def job(self, name, done_text, button=None, busy="Working…", determinate=False, stop=None, **kw):
        s = self._live(kw.get("paths") or [kw.get("path") or ""])
        if s is None:
            super().job(name, done_text, button, busy, determinate, stop, **kw)
            return
        kw.pop("path", None)
        kw.pop("out", None)
        kw["password"] = s.password or ""
        if button:
            button.setEnabled(False)

        def done(res):
            if button:
                button.setEnabled(True)
            text = done_text(res)[0].partition(" · ")[0]
            self.result.done(f"{text} – in the open PDF, not saved yet", [])
            self.show_b.show()

        def bad(msg):
            if button:
                button.setEnabled(True)
            self.result.fail(msg)
        self.result.busy(busy, determinate)
        on_open(self.pg.tools["edit"], s, name, kw, done, bad, self.prog)

    def _need(self, need="modify") -> tuple[str, str] | None:
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return None
        s = self._live([p])
        pw = s.password or "" if s is not None else password_for(self, p, need)
        if pw is None:
            return None
        return p, pw


# ============================================================================ crop & resize
class PageSetupTool(_FileTool):
    key = "pagesetup"
    IN_PLACE = True

    def __init__(self, page):
        super().__init__(page)
        tabs = QTabWidget()
        tabs.addTab(self._crop_tab(), "Crop")
        tabs.addTab(self._resize_tab(), "Resize")
        tabs.addTab(self._labels_tab(), "Page labels")
        tabs.setTabToolTip(2, "The page numbers a viewer shows – i, ii, iii for the front matter, then 1, 2, 3 …")
        self.tabs = tabs
        self._start(tabs)

    # ---- crop
    def _crop_tab(self):
        f = QFormLayout()
        self.c_how = QComboBox()
        self.c_how.addItem("Take off the white border (found by itself)", "auto")
        self.c_how.addItem("Take off these margins", "margins")
        self.c_how.currentIndexChanged.connect(self._crop_how)
        f.addRow("Crop", self.c_how)
        self.c_pad = QDoubleSpinBox(minimum=0, maximum=50, value=5, suffix=" mm")
        self.c_same = QCheckBox("The same box for all pages (they stay the same size)")
        self.c_same.setChecked(True)
        f.addRow("Keep round the content", self.c_pad)
        f.addRow("", self.c_same)
        grid = QGridLayout()
        self.c_m = {}
        for i, (k, label) in enumerate((("left", "Left"), ("top", "Top"), ("right", "Right"), ("bottom", "Bottom"))):
            sb = QDoubleSpinBox(minimum=0, maximum=500, value=10, suffix=" mm")
            self.c_m[k] = sb
            grid.addWidget(QLabel(label), i // 2, (i % 2) * 2)
            grid.addWidget(sb, i // 2, (i % 2) * 2 + 1)
        self.c_grid = QWidget()
        self.c_grid.setLayout(grid)
        f.addRow("Margins (as seen)", self.c_grid)
        self.c_pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        f.addRow("Pages", self.c_pages)
        self.c_go = _go("Crop", "crop")
        self.c_go.clicked.connect(self.crop)
        self.c_undo = QPushButton(theme.icon("arrow-expand-all"), "Show whole pages again")
        self.c_undo.setToolTip("Show whole pages again")
        self.c_undo.clicked.connect(self.uncrop)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.c_undo)
        row.addWidget(self.c_go)
        self._crop_how()
        return _tab(f, _hint("Nothing is thrown away: the crop is the page's visible area, so it can be undone here "
                             "or in another PDF program."), row)

    def _crop_how(self, *_a):
        auto = self.c_how.currentData() == "auto"
        self.c_pad.setEnabled(auto)
        self.c_same.setEnabled(auto)
        self.c_grid.setEnabled(not auto)

    def crop(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        out = self.default_out(p, "_cropped")
        auto = self.c_how.currentData() == "auto"
        margins = [self.c_m[k].value() for k in ("left", "top", "right", "bottom")]
        self.job("crop_pages", lambda r: (f"Cropped {r[1]} page(s) · {os.path.basename(r[0])}", [r[0]]), self.c_go,
                 busy="Cropping…", path=p, out=out, margins_mm=margins, auto=auto, pad_mm=self.c_pad.value(),
                 same=self.c_same.isChecked(), pages=self.c_pages.text().strip(), password=pw)

    def uncrop(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        out = self.default_out(p, "_whole pages")
        self.job("uncrop_pages", lambda r: (f"{r[1]} page(s) shown whole · {os.path.basename(r[0])}", [r[0]]),
                 self.c_undo, busy="Working…", path=p, out=out, pages=self.c_pages.text().strip(), password=pw)

    # ---- resize
    def _resize_tab(self):
        f = QFormLayout()
        self.r_paper = QComboBox()
        for k, (name, w, h) in pp.PAPERS.items():
            self.r_paper.addItem(f"{name} ({w / pp.MM:.0f} × {h / pp.MM:.0f} mm)", k)
        self.r_paper.addItem("My own size…", "custom")
        self.r_paper.currentIndexChanged.connect(self._paper)
        self.r_w = QDoubleSpinBox(minimum=20, maximum=5000, value=210, suffix=" mm")
        self.r_h = QDoubleSpinBox(minimum=20, maximum=5000, value=297, suffix=" mm")
        size = QHBoxLayout()
        size.addWidget(self.r_w)
        size.addWidget(QLabel("×"))
        size.addWidget(self.r_h)
        self.r_size = QWidget()
        self.r_size.setLayout(size)
        self.r_mode = QComboBox()
        self.r_mode.addItem("Scale the content to fit, centred", "fit")
        self.r_mode.addItem("Keep the content's size, centred on the new sheet", "keep")
        self.r_orient = QComboBox()
        for label, v in (("As each page is", "auto"), ("Portrait", "portrait"), ("Landscape", "landscape")):
            self.r_orient.addItem(label, v)
        self.r_margin = QDoubleSpinBox(minimum=0, maximum=100, value=0, suffix=" mm")
        self.r_pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        f.addRow("Paper", self.r_paper)
        f.addRow("Size", self.r_size)
        f.addRow("Content", self.r_mode)
        f.addRow("Turned", self.r_orient)
        f.addRow("Margin", self.r_margin)
        f.addRow("Pages", self.r_pages)
        self.r_go = _go("Resize", "arrow-expand-all")
        self.r_go.clicked.connect(self.resize_pages)
        self._paper()
        return _tab(f, _hint("Text stays text and stays sharp; comments, links and form fields move with the "
                             "content. Mixed sizes (a Letter page in an A4 file) become one size."), self.r_go)

    def _paper(self, *_a):
        self.r_size.setEnabled(self.r_paper.currentData() == "custom")

    def resize_pages(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        paper = self.r_paper.currentData()
        out = self.default_out(p, "_" + (paper if paper != "custom" else "resized"))
        self.job("resize_pages", lambda r: (f"Resized {r[1]} page(s) · {os.path.basename(r[0])}", [r[0]]),
                 self.r_go, busy="Resizing…", path=p, out=out, paper=paper, width_mm=self.r_w.value(),
                 height_mm=self.r_h.value(), mode=self.r_mode.currentData(), margin_mm=self.r_margin.value(),
                 orient=self.r_orient.currentData(), pages=self.r_pages.text().strip(), password=pw)

    # ---- page labels
    def _labels_tab(self):
        self.l_table = QTableWidget(0, 4)
        self.l_table.setHorizontalHeaderLabels(["From page", "Numbers", "Prefix", "First number"])
        self.l_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.l_table.verticalHeader().hide()
        self.l_table.verticalHeader().setDefaultSectionSize(38)       # (room for the boxes in each row)
        add = QPushButton(theme.icon("plus"), "Add a part")
        add.clicked.connect(lambda: self._label_row())
        rem = QPushButton(theme.icon("minus"), "Remove")
        rem.clicked.connect(self._label_remove)
        self.l_preview = QLabel("", objectName="hint", wordWrap=True)
        self.l_go = _go("Save labels", "content-save-outline")
        self.l_go.clicked.connect(self.save_labels)
        self.l_clear = QPushButton("Remove all labels")
        self.l_clear.clicked.connect(lambda: self.save_labels(clear=True))
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(_hint("Each part starts at a page and numbers its pages its own way – e.g. the cover and contents "
                          "i, ii, iii, then the chapters 1, 2, 3; an appendix A-1, A-2. Viewers show these in the "
                          "page box and Go to page understands them."))
        v.addWidget(self.l_table, 1)
        r = QHBoxLayout()
        r.addWidget(add)
        r.addWidget(rem)
        r.addStretch(1)
        r.addWidget(self.l_clear)
        r.addWidget(self.l_go)
        v.addLayout(r)
        v.addWidget(self.l_preview)
        return w

    def _label_row(self, start=1, style="D", prefix="", first=1):
        r = self.l_table.rowCount()
        self.l_table.insertRow(r)
        sp = QSpinBox(minimum=1, maximum=99999, value=start)
        st = QComboBox()
        for k, label in pp.LABEL_STYLES.items():
            st.addItem(label, k)
        st.setCurrentIndex(max(0, st.findData(style)))
        pre = QLineEdit(prefix)
        fn = QSpinBox(minimum=1, maximum=99999, value=first)
        for c, wdg in enumerate((sp, st, pre, fn)):
            self.l_table.setCellWidget(r, c, wdg)
        sp.valueChanged.connect(lambda _v: self._label_preview())
        st.currentIndexChanged.connect(lambda _v: self._label_preview())
        pre.textChanged.connect(lambda _v: self._label_preview())
        fn.valueChanged.connect(lambda _v: self._label_preview())
        self._label_preview()

    def _label_remove(self):
        r = self.l_table.currentRow()
        if r >= 0:
            self.l_table.removeRow(r)
            self._label_preview()

    def label_rules(self) -> list[dict]:
        out = []
        for r in range(self.l_table.rowCount()):
            sp, st, pre, fn = (self.l_table.cellWidget(r, c) for c in range(4))
            out.append({"startpage": sp.value() - 1, "style": st.currentData(), "prefix": pre.text(),
                        "firstpagenum": fn.value()})
        return out

    def _label_preview(self):
        n = self._pages()
        if not n or not self.l_table.rowCount():
            self.l_preview.setText("")
            return
        labs = pp.label_preview(self.label_rules(), n, 12)
        self.l_preview.setText("Pages will show: " + ", ".join(labs) + (" …" if n > 12 else ""))

    def _pages(self) -> int:
        return self.look(lambda d: d.page_count, 0)

    def _file_changed(self, p):
        super()._file_changed(p)
        self.l_table.setRowCount(0)
        if not p:
            self._label_preview()
            return
        rules = self.look(lambda d: d.get_page_labels() if d.is_pdf else [], []) or []
        for rule in rules:
            self._label_row(rule.get("startpage", 0) + 1, rule.get("style", "D"), rule.get("prefix", ""),
                            rule.get("firstpagenum", 1))
        if not rules:
            self._label_row()

    def save_labels(self, clear: bool = False):
        got = self._need()
        if not got:
            return
        p, pw = got
        out = self.default_out(p, "_labels")
        rules = [] if clear else self.label_rules()
        self.job("page_labels", lambda r: ((f"{r[1]} label part(s) saved" if r[1] else "Labels removed") +
                                           f" · {os.path.basename(r[0])}", [r[0]]),
                 self.l_go, busy="Saving…", path=p, out=out, rules=rules, password=pw)


# ============================================================================ headers, footers, Bates, stamps
class StampsTool(_FileTool):
    key = "stamps"
    IN_PLACE = True

    def __init__(self, page):
        super().__init__(page)
        tabs = QTabWidget()
        tabs.addTab(self._hf_tab(), "Header && footer")
        tabs.addTab(self._bates_tab(), "Bates numbers")
        tabs.setTabToolTip(1, "Legal numbering: a prefix and a running number on every page, across several files")
        tabs.addTab(self._text_tab(), "Text watermark")
        tabs.addTab(self._logo_tab(), "Picture watermark")
        tabs.addTab(self._bg_tab(), "Background")
        self.tabs = tabs
        self._start(tabs)

    def _hf_tab(self):
        grid = QGridLayout()
        self.hf: dict[str, QLineEdit] = {}
        for i, spot in enumerate(pp.SPOTS):
            e = QLineEdit(placeholderText=pp.SPOT_NAMES[spot])
            self.hf[spot] = e
            grid.addWidget(e, i // 3, i % 3)
        self.hf["bottom-center"].setText("Page {n} of {total}")
        f = QFormLayout()
        self.h_size = QDoubleSpinBox(minimum=5, maximum=48, value=9, suffix=" pt")
        self.h_color = QComboBox()
        for label, c in (("Black", "#000000"), ("Grey", "#666666"), ("Blue", "#1f4e9c"), ("Red", "#b3261e")):
            self.h_color.addItem(label, c)
        self.h_margin = QDoubleSpinBox(minimum=2, maximum=60, value=10, suffix=" mm")
        self.h_start = QSpinBox(minimum=0, maximum=999999, value=1)
        self.h_skip = QCheckBox("Not on the first page (a cover)")
        self.h_pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        f.addRow("Size", self.h_size)
        f.addRow("Colour", self.h_color)
        f.addRow("From the edge", self.h_margin)
        f.addRow("{n} starts at", self.h_start)
        f.addRow("", self.h_skip)
        f.addRow("Pages", self.h_pages)
        self.h_go = _go("Add", "text-box-outline")
        self.h_go.clicked.connect(self.add_hf)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(_hint("Top row: the header – bottom row: the footer (left, centre, right). Fill in any of them; "
                          "these are replaced on each page: " + ", ".join(f"{k} = {d}" for k, d in
                                                                         pp.VARIABLES.items()) + ". Any language."))
        v.addLayout(grid)
        v.addLayout(f)
        v.addWidget(self.h_go, 0, Qt.AlignRight)
        v.addStretch(1)
        return w

    def add_hf(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        texts = {k: e.text() for k, e in self.hf.items() if e.text().strip()}
        if not texts:
            self.result.fail("Type a header or a footer first.")
            return
        out = self.default_out(p, "_header")
        self.job("headers_footers", lambda r: (f"Added to {r[1]} page(s) · {os.path.basename(r[0])}", [r[0]]),
                 self.h_go, busy="Adding…", path=p, out=out, texts=texts, size=self.h_size.value(),
                 color=self.h_color.currentData(), margin_mm=self.h_margin.value(), start=self.h_start.value(),
                 skip_first=self.h_skip.isChecked(), pages=self.h_pages.text().strip(), password=pw)

    def _bates_tab(self):
        f = QFormLayout()
        self.b_prefix = QLineEdit(placeholderText="e.g. ABC")
        self.b_suffix = QLineEdit()
        self.b_start = QSpinBox(minimum=0, maximum=999999999, value=1)
        self.b_digits = QSpinBox(minimum=1, maximum=12, value=6)
        self.b_spot = QComboBox()
        for k in pp.SPOTS:
            self.b_spot.addItem(pp.SPOT_NAMES[k], k)
        self.b_spot.setCurrentIndex(self.b_spot.findData("bottom-right"))
        self.b_example = QLabel("", objectName="hint")
        for w in (self.b_prefix, self.b_suffix):
            w.textChanged.connect(self._bates_example)
        for w in (self.b_start, self.b_digits):
            w.valueChanged.connect(self._bates_example)
        self.b_more = []
        self.b_list = QLabel("", objectName="hint", wordWrap=True)
        more = QPushButton(theme.icon("file-plus-outline"), "More files after this one…")
        more.setToolTip("More files after this")
        more.clicked.connect(self._bates_more)
        f.addRow("Prefix", self.b_prefix)
        f.addRow("First number", self.b_start)
        f.addRow("Digits", self.b_digits)
        f.addRow("Suffix", self.b_suffix)
        f.addRow("Where", self.b_spot)
        f.addRow("Looks like", self.b_example)
        self.b_go = _go("Number", "file-certificate-outline")
        self.b_go.clicked.connect(self.add_bates)
        row = QHBoxLayout()
        row.addWidget(more)
        row.addStretch(1)
        row.addWidget(self.b_go)
        self._bates_example()
        return _tab(f, self.b_list, row)

    def _bates_example(self, *_a):
        self.b_example.setText(pp.bates_text(self.b_prefix.text(), self.b_start.value(), self.b_digits.value(),
                                             self.b_suffix.text()))

    def _bates_more(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "More PDFs to number (in this order)", last_folder(), PDF_FILTER)
        if ps:
            remember_folder(ps)
            self.b_more = ps
            self.b_list.setText("Then: " + ", ".join(os.path.basename(x) for x in ps))

    def add_bates(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        files = [p] + [x for x in self.b_more if x != p]

        def text(res):
            first, last = res[0][1], res[-1][2]
            a = pp.bates_text(self.b_prefix.text(), first, self.b_digits.value(), self.b_suffix.text())
            b = pp.bates_text(self.b_prefix.text(), last, self.b_digits.value(), self.b_suffix.text())
            return (f"{len(res)} files numbered {a} – {b}" if len(res) > 1 else f"Pages numbered {a} – {b}"), \
                [r[0] for r in res]
        self.job("bates_files", text, self.b_go, busy="Numbering…", determinate=len(files) > 1, paths=files,
                 prefix=self.b_prefix.text(), start=self.b_start.value(), digits=self.b_digits.value(),
                 suffix=self.b_suffix.text(), spot=self.b_spot.currentData(), password=pw)

    def _text_tab(self):
        f = QFormLayout()
        self.t_text = QComboBox()
        self.t_text.setEditable(True)
        self.t_text.addItems(["DRAFT", "COPY", "CONFIDENTIAL", "SAMPLE", "PAID", "গোপনীয়", "गोपनीय"])
        self.t_size = QSpinBox(minimum=10, maximum=200, value=60, suffix=" pt")
        self.t_color = QComboBox()
        for label, c in (("Red", "#c0392b"), ("Grey", "#7f8c8d"), ("Blue", "#1f4e9c"), ("Black", "#000000")):
            self.t_color.addItem(label, c)
        self.t_opacity = QSpinBox(minimum=5, maximum=100, value=25, suffix=" %")
        self.t_angle = QSpinBox(minimum=0, maximum=180, value=45, suffix=" °")
        self.t_behind = QCheckBox("Behind the text")
        self.t_pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        f.addRow("Text", self.t_text)
        f.addRow("Size", self.t_size)
        f.addRow("Colour", self.t_color)
        f.addRow("Shows", self.t_opacity)
        f.addRow("Angle", self.t_angle)
        f.addRow("", self.t_behind)
        f.addRow("Pages", self.t_pages)
        self.t_go = _go("Add", "text-box-outline")
        self.t_go.clicked.connect(self.add_text)
        return _tab(f, self.t_go)

    def add_text(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        text = self.t_text.currentText().strip()
        if not text:
            self.result.fail("Type the watermark text.")
            return
        out = self.default_out(p, "_watermark")
        self.job("watermark", lambda r: (f"Added to {r[1]} page(s) · {os.path.basename(r[0])}", [r[0]]),
                 self.t_go, busy="Adding…", path=p, out=out, text=text, size=self.t_size.value(),
                 color=self.t_color.currentData(), opacity=self.t_opacity.value() / 100, angle=self.t_angle.value(),
                 behind=self.t_behind.isChecked(), pages=self.t_pages.text().strip(), password=pw)

    def _logo_tab(self):
        f = QFormLayout()
        self.w_image = FileField("A picture – your logo, a seal…", filters=PICTURE_FILTER, closable=False)
        self.w_opacity = QSpinBox(minimum=5, maximum=100, value=30, suffix=" %")
        self.w_width = QSpinBox(minimum=5, maximum=100, value=40, suffix=" % of the page width")
        self.w_layout = QComboBox()
        self.w_layout.addItem("Once, in the middle", "center")
        self.w_layout.addItem("Repeated over the page", "tile")
        self.w_behind = QCheckBox("Behind the text")
        self.w_pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        f.addRow("Picture", self.w_image)
        f.addRow("Shows", self.w_opacity)
        f.addRow("Size", self.w_width)
        f.addRow("Placed", self.w_layout)
        f.addRow("", self.w_behind)
        f.addRow("Pages", self.w_pages)
        self.w_go = _go("Add", "image-outline")
        self.w_go.clicked.connect(self.add_logo)
        return _tab(f, self.w_go)

    def add_logo(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        img = self.w_image.path
        if not os.path.isfile(img):
            self.result.fail("Choose the picture first.")
            return
        out = self.default_out(p, "_watermark")
        self.job("image_watermark", lambda r: (f"Added to {r[1]} page(s) · {os.path.basename(r[0])}", [r[0]]),
                 self.w_go, busy="Adding…", path=p, out=out, image=img, opacity=self.w_opacity.value() / 100,
                 width_pct=self.w_width.value(), layout=self.w_layout.currentData(),
                 behind=self.w_behind.isChecked(), pages=self.w_pages.text().strip(), password=pw)

    def _bg_tab(self):
        f = QFormLayout()
        self.g_kind = QComboBox()
        self.g_kind.addItem("A colour", "color")
        self.g_kind.addItem("A picture (stretched to the page)", "image")
        self.g_color = QComboBox()
        for label, c in (("Cream", "#fbf6e9"), ("Light grey", "#f1f1f1"), ("Light blue", "#eaf2fb"),
                         ("Light green", "#edf7ee"), ("Light yellow", "#fffbe0")):
            self.g_color.addItem(label, c)
        self.g_color.setEditable(True)
        self.g_color.setToolTip("Or type a colour like #ffeedd")
        self.g_image = FileField("A picture…", filters=PICTURE_FILTER, closable=False)
        self.g_pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        f.addRow("Background", self.g_kind)
        f.addRow("Colour", self.g_color)
        f.addRow("Picture", self.g_image)
        f.addRow("Pages", self.g_pages)
        self.g_go = _go("Add", "palette-outline")
        self.g_go.clicked.connect(self.add_background)
        return _tab(f, _hint("Behind everything on the page. A scanned page is one big picture, so a background "
                             "doesn't show behind it."), self.g_go)

    def add_background(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        kind = self.g_kind.currentData()
        color = self.g_color.currentData() if self.g_color.currentText() == self.g_color.itemText(
            self.g_color.currentIndex()) else self.g_color.currentText().strip()
        img = self.g_image.path if kind == "image" else ""
        if kind == "image" and not os.path.isfile(img):
            self.result.fail("Choose the picture first.")
            return
        out = self.default_out(p, "_background")
        self.job("background", lambda r: (f"Added to {r[1]} page(s) · {os.path.basename(r[0])}", [r[0]]),
                 self.g_go, busy="Adding…", path=p, out=out, color="" if img else color, image=img,
                 pages=self.g_pages.text().strip(), password=pw)


# ============================================================================ PDF/A & accessibility
class StandardsTool(_FileTool):
    key = "standards"

    def __init__(self, page):
        super().__init__(page)
        tabs = QTabWidget()
        tabs.addTab(self._pdfa_tab(), "PDF/A (archive)")
        tabs.addTab(self._a11y_tab(), "Accessibility")
        self.tabs = tabs
        self._start(tabs)

    def _list(self) -> QTreeWidget:
        t = QTreeWidget()
        t.setHeaderLabels(["", "Check"])
        t.setRootIsDecorated(False)
        t.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        t.header().setSectionResizeMode(1, QHeaderView.Stretch)
        t.setWordWrap(True)
        return t

    def _fill(self, tree: QTreeWidget, rows):
        tree.clear()
        icons = {"ok": ("check-circle-outline", theme.OK), "fail": ("alert-outline", theme.ERR),
                 "note": ("information-outline", theme.MUTED), "manual": ("eye-outline", theme.MUTED)}
        for status, text in rows:
            it = QTreeWidgetItem(["", text])
            name, col = icons.get(status, icons["note"])
            it.setIcon(0, theme.icon(name, col))
            it.setToolTip(1, text)
            it.setData(0, Qt.UserRole, status)
            tree.addTopLevelItem(it)

    def _pdfa_tab(self):
        self.a_list = self._list()
        self.a_part = QComboBox()
        for k, label in pp.PDFA_PARTS.items():
            self.a_part.addItem(label, k)
        self.a_rebuild = QCheckBox("Rebuild pages whose fonts aren't in the file (as a picture, the text kept "
                                   "searchable)")
        self.a_rebuild.setChecked(True)
        self.a_check = QPushButton(theme.icon("clipboard-check-outline"), "Check")
        self.a_check.clicked.connect(self.check_pdfa)
        self.a_go = _go("Make a PDF/A copy", "archive-outline")
        self.a_go.clicked.connect(self.make_pdfa)
        f = QFormLayout()
        f.addRow("Kind", self.a_part)
        f.addRow("", self.a_rebuild)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(_hint("PDF/A is the PDF for keeping: everything needed to show it is inside the file, so it "
                          "looks the same in 50 years. Courts, offices and libraries often ask for it."))
        v.addWidget(self.a_list, 1)
        v.addLayout(f)
        r = QHBoxLayout()
        r.addStretch(1)
        r.addWidget(self.a_check)
        r.addWidget(self.a_go)
        v.addLayout(r)
        return w

    def check_pdfa(self):
        got = self._need(None)
        if not got:
            return
        p, pw = got
        self.a_check.setEnabled(False)

        def done(rows):
            self.a_check.setEnabled(True)
            self._fill(self.a_list, rows)
            bad = sum(1 for s, _t in rows if s == "fail")
            self.result.done("Ready for PDF/A" if not bad else f"{bad} thing(s) to change – Make a PDF/A copy "
                                                              "changes them", [])

        def fail(msg):
            self.a_check.setEnabled(True)
            self.result.fail(msg)
        self.result.busy("Checking…")
        from .. import pdf_jobs
        run_in_thread(lambda: pdf_jobs.run("pdfa_check", path=p, password=pw), done, fail)

    def make_pdfa(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        out = self.default_out(p, "_PDFA")

        def text(r):
            path_, notes = r
            self._fill(self.a_list, [("ok", n) for n in notes] or [("ok", "Nothing needed changing")])
            return f"Made {os.path.basename(path_)}" + (f" – {len(notes)} change(s), listed above" if notes else ""), \
                [path_]
        self.job("make_pdfa", text, self.a_go, busy="Making the PDF/A copy…", path=p, out=out,
                 part=self.a_part.currentData(), rebuild=self.a_rebuild.isChecked(), password=pw)

    def _a11y_tab(self):
        self.x_list = self._list()
        self.x_title = QLineEdit(placeholderText="the document's title (empty: keep it, or the file name)")
        self.x_lang = QComboBox()
        self.x_lang.addItem("Keep as it is", "")
        for k, label in pp.A11Y_LANGS.items():
            self.x_lang.addItem(label, k)
        self.x_check = QPushButton(theme.icon("clipboard-check-outline"), "Check")
        self.x_check.clicked.connect(self.check_a11y)
        self.x_go = _go("Fix what can be fixed", "auto-fix")
        self.x_go.clicked.connect(self.fix_a11y)
        f = QFormLayout()
        f.addRow("Title", self.x_title)
        f.addRow("Language", self.x_lang)
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(_hint("For people who use a screen reader or large text. The list is Acrobat's accessibility "
                          "check as far as it can be checked by a program – the rest is marked to check by eye."))
        v.addWidget(self.x_list, 1)
        v.addLayout(f)
        r = QHBoxLayout()
        r.addStretch(1)
        r.addWidget(self.x_check)
        r.addWidget(self.x_go)
        v.addLayout(r)
        return w

    def check_a11y(self):
        got = self._need(None)
        if not got:
            return
        p, pw = got
        self.x_check.setEnabled(False)

        def done(rows):
            self.x_check.setEnabled(True)
            self._fill(self.x_list, [(r["status"], r["text"] + ("  (can be fixed here)" if r["fix"] else ""))
                                     for r in rows])
            bad = sum(1 for r in rows if r["status"] == "fail")
            fix = sum(1 for r in rows if r["fix"])
            self.result.done(f"{bad} problem(s), {fix} can be fixed here" if bad else "No problems found", [])

        def fail(msg):
            self.x_check.setEnabled(True)
            self.result.fail(msg)
        self.result.busy("Checking…")
        from .. import pdf_jobs
        run_in_thread(lambda: pdf_jobs.run("a11y_check", path=p, password=pw), done, fail)

    def fix_a11y(self):
        got = self._need()
        if not got:
            return
        p, pw = got
        out = self.default_out(p, "_accessible")

        def text(r):
            path_, done = r
            self._fill(self.x_list, [("ok", d) for d in done])
            return f"Made {os.path.basename(path_)} – check it again to see what is left", [path_]
        self.job("a11y_fix", text, self.x_go, busy="Fixing…", path=p, out=out, title=self.x_title.text().strip(),
                 lang=self.x_lang.currentData(), password=pw)
