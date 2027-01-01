"""Phase 76 – three PDF tools (udp/pdf_review.py does the work):

* **Comment & mark up** (`ReviewTool`): highlight / underline / strike-out / squiggly the words in a dragged box,
  sticky notes, text boxes, rectangles, ellipses, lines, arrows, the pen, stamps (the standard words or your own) – in
  a colour, with your name; the comments list (replies, Done, edit, delete, go to it), a summary (PDF or text), Save
  into the same file (incremental) or Save as.
* **Fill & sign** (`FillSignTool`): typed text, the date, ✓ ✗ ●, your signature and initials (drawn with the mouse,
  typed in a handwriting font, or a photo of your signature on paper – kept on this PC for next time); click to
  place, drag to move, the corner to resize; saved as a copy, written into the page (or kept movable).
* **Bookmarks, links & more** (`DocInfoTool`): bookmarks (add at the page shown, rename, nest, order, delete), links
  (drag a box → a web address or a page), attachments, layers shown when the file opens, the properties (title,
  author… how it opens) and what's inside (pages, size, version, fonts).

New tools in PDF Tools' list, in the app's present look (no other screen changed)."""
from __future__ import annotations

import getpass
import os
import time

import pymupdf as fitz
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QImage, QKeySequence, QPainter, QPainterPath, QPen,
                           QPixmap, QShortcut)
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPushButton, QSplitter, QTabWidget, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import pdf_review as pr
from . import save_live, spell_ui, theme
from .pdf_page import FileField, PdfView, Tool, open_with_password

_TOOLS = [  # (key, label, icon, canvas mode, tip)
    ("select", "Select", "cursor-default-outline", "click", "Click a comment to select it – drag to move it, Del to "
                                                            "delete it"),
    ("highlight", "Highlight", "marker", "words", "Drag along the words"),
    ("underline", "Underline", "format-underline", "words", "Drag along the words"),
    ("strikeout", "Strike-out", "format-strikethrough", "words", "Drag along the words"),
    ("squiggly", "Squiggly", "wave", "words", "Drag along the words"),
    ("note", "Note", "comment-outline", "click", "Click where the note goes"),
    ("textbox", "Text box", "format-textbox", "draw", "Drag a box, then type"),
    ("rect", "Rectangle", "rectangle-outline", "draw", "Drag a box"),
    ("ellipse", "Ellipse", "ellipse-outline", "draw", "Drag a box"),
    ("line", "Line", "vector-line", "line", "Drag from one end to the other"),
    ("arrow", "Arrow", "arrow-top-right", "line", "Drag from the tail to the point"),
    ("ink", "Pen", "draw", "ink", "Draw with the mouse – each stroke is one comment"),
]


class UndoSteps:
    """Phase 94 (the owner: "every visible change should be reversible with a keyboard shortcut – a highlight, for
    example"): Ctrl+Z / Ctrl+Y (and Ctrl+Shift+Z) for a tool. The tool says what its state is (`_undo_state`) and
    how to go back to one (`_undo_restore`); it calls `_remember()` before each change."""
    UNDO_STEPS = 60

    def _undo_init(self):
        self._undo_list: list = []
        self._redo_list: list = []
        for keys, fn in ((QKeySequence.Undo, self.undo), (QKeySequence("Ctrl+Y"), self.redo),
                         (QKeySequence("Ctrl+Shift+Z"), self.redo)):
            QShortcut(keys, self, activated=fn, context=Qt.WidgetWithChildrenShortcut)

    def _remember(self):
        try:
            self._undo_list.append(self._undo_state())
        except Exception:  # noqa: BLE001 – nothing open: nothing to remember
            return
        del self._undo_list[:-self.UNDO_STEPS]
        self._redo_list.clear()

    def _undo_forget(self):
        self._undo_list.clear()
        self._redo_list.clear()

    def undo(self) -> bool:
        return self._step(self._undo_list, self._redo_list, "Undone")

    def redo(self) -> bool:
        return self._step(self._redo_list, self._undo_list, "Redone")

    def _step(self, src: list, dst: list, word: str) -> bool:
        if not src:
            return False
        try:
            dst.append(self._undo_state())
            self._undo_restore(src.pop())
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't go back: {e}")
            return False
        left = len(self._undo_list)
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"{word} – Ctrl+Z goes back, Ctrl+Y forward" +
                                (f" ({left} step{'s' if left != 1 else ''} left)" if word == "Undone" else ""))
        return True

    # ---- for a tool holding an open PDF (self.doc, self.password)
    def _doc_bytes(self) -> bytes:
        if self.doc is None:
            raise ValueError("nothing open")
        keep = getattr(self.doc, "_udp_protection", None)
        return self.doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP) if keep else self.doc.tobytes()

    def _doc_from(self, data: bytes):
        prot = getattr(self.doc, "_udp_protection", None)
        doc = fitz.open("pdf", data)
        if doc.needs_pass or self.password:
            doc.authenticate(self.password)
        doc._udp_protection = dict(prot) if prot else None
        old, pno = self.doc, self.view.pno
        self.doc = doc
        self.view.set_doc(doc, min(pno, doc.page_count - 1))
        if old is not None:
            old.close()
        self.dirty = True


def _author(s) -> str:
    name = getattr(s, "review_author", "") or getattr(s, "display_name", "")
    if not name:
        try:
            name = getpass.getuser()
        except Exception:  # noqa: BLE001
            name = ""
    return name


def _qcolor(rgb) -> QColor:
    return QColor.fromRgbF(*rgb)


def _colour_combo(names, current: str = "") -> QComboBox:
    c = QComboBox()
    for name, rgb in names.items():
        pm = QPixmap(14, 14)
        pm.fill(_qcolor(rgb))
        from PySide6.QtGui import QIcon
        c.addItem(QIcon(pm), name, name)
    c.setCurrentIndex(max(0, c.findData(current)))
    return c


def _flow(widgets) -> QWidget:
    """The tool's buttons in one wrapping row (gui/flow.py) – the bar above the page never holds the window wide."""
    from PySide6.QtWidgets import QSizePolicy

    from .flow import FlowLayout
    w = QWidget()
    lay = FlowLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    for x in widgets:
        lay.addWidget(x)
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return w


def _ask_save_path(parent, src: str, suffix: str, filt: str = "PDF files (*.pdf)", ext: str = ".pdf") -> str:
    from .. import pdf_tools as pt
    out, _f = QFileDialog.getSaveFileName(parent, "Save as", pt.out_path(src, suffix, ext), filt)
    return out


# ============================================================================ Comment & mark up
class ReviewTool(UndoSteps, Tool):
    key = "review"

    def __init__(self, page):
        super().__init__(page)
        self.doc: fitz.Document | None = None
        self.path, self.password = "", ""
        self.dirty = False
        self.sel_xref = 0
        self.file = FileField()
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.view = PdfView()
        c = self.view.canvas
        c.rect_drawn.connect(self._drawn)
        c.words_drawn.connect(self._words_drawn)
        c.words_of = self._words_of
        c.clicked.connect(self._clicked)
        c.line_drawn.connect(self._line)
        c.stroke_drawn.connect(self._stroke)
        c.rect_moved.connect(self._moved)
        self.view.page_changed.connect(lambda _p: self._select(0))
        # the tool buttons, above the page
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QToolButton] = {}
        bar = []
        for key, label, icon, _mode, tip in _TOOLS:
            b = QToolButton(icon=theme.icon(icon))
            b.setCheckable(True)
            b.setToolTip(label)                      # (Phase 88: how to use each – in Help & tips)
            b.setAutoRaise(True)
            self.group.addButton(b)
            b.clicked.connect(lambda _c=False, k=key: self.set_mode(k))
            self.buttons[key] = b
            bar.append(b)
        self.stamp_b = QToolButton(icon=theme.icon("stamper"))
        self.stamp_b.setToolTip("Stamp")
        self.stamp_b.setPopupMode(QToolButton.InstantPopup)
        self.stamp_b.setCheckable(True)
        self.group.addButton(self.stamp_b)
        m = QMenu(self.stamp_b)
        for word in pr.STAMPS:
            m.addAction(word, lambda w=word: self._stamp_mode(w))
        m.addSeparator()
        m.addAction("Your own words…", self._own_stamp)
        self.stamp_b.setMenu(m)
        self.buttons["stamp"] = self.stamp_b
        bar.append(self.stamp_b)
        self.colour = _colour_combo(pr.COLORS, getattr(self.s, "review_colour", "Yellow"))
        self.colour.setToolTip("The colour of new comments")
        self.colour.currentIndexChanged.connect(self._colour_changed)
        bar.append(self.colour)
        self.view.add_tools([_flow(bar)])               # (wraps onto more lines on a narrow window)
        self.stamp_word = pr.STAMPS[0]
        self.mode = "select"
        self.buttons["select"].setChecked(True)
        # the comments list
        self.author = QLineEdit(_author(self.s), placeholderText="your name")
        self.author.setToolTip("Your name")
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Page", "Comment", "By", "When"])
        self.tree.setColumnWidth(0, 44)
        self.tree.setColumnWidth(1, 190)
        self.tree.itemClicked.connect(self._picked)
        self.tree.itemDoubleClicked.connect(self._edit_text)
        self.count = QLabel("", objectName="hint", wordWrap=True)
        rep = QPushButton(theme.icon("reply"), "Reply…")
        rep.clicked.connect(self._reply)
        ed = QPushButton(theme.icon("pencil-outline"), "Edit…")
        ed.clicked.connect(lambda: self._edit_text(self.tree.currentItem()))
        self.done_b = QPushButton(theme.icon("check"), "Done")
        self.done_b.setToolTip("Done")
        self.done_b.clicked.connect(self._toggle_done)
        dele = QPushButton(theme.icon("delete-outline"), "Delete")
        dele.clicked.connect(self._delete)
        summ = QPushButton(theme.icon("file-document-outline"), "Summary…")
        summ.setToolTip("Summary")
        summ.clicked.connect(self._summary)
        self.save_b = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save", objectName="primary")
        self.save_b.setToolTip("Save")
        self.save_b.clicked.connect(lambda: self.save())
        save_as = QPushButton("Save as…")
        save_as.clicked.connect(lambda: self.save(as_copy=True))
        right = QVBoxLayout()
        row = QHBoxLayout()
        row.addWidget(QLabel("Your name"))
        row.addWidget(self.author, 1)
        right.addLayout(row)
        right.addWidget(QLabel("<b>Comments</b>"))
        right.addWidget(self.tree, 1)
        right.addWidget(self.count)
        from PySide6.QtWidgets import QGridLayout
        r1 = QGridLayout()                                   # (two by two: they fit the panel)
        for n, b in enumerate((rep, ed, self.done_b, dele)):
            r1.addWidget(b, n // 2, n % 2)
        right.addLayout(r1)
        r2 = QHBoxLayout()
        r2.addWidget(summ)
        r2.addStretch(1)
        r2.addWidget(save_as)
        r2.addWidget(self.save_b)
        right.addLayout(r2)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(320)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(rw)
        split.setStretchFactor(0, 1)
        split.setSizes([760, 360])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(split, 1)
        lay.addWidget(self.result)
        QShortcut(QKeySequence.Delete, self, activated=self._delete, context=Qt.WidgetWithChildrenShortcut)
        self._undo_init()                                    # Phase 94: Ctrl+Z / Ctrl+Y for every comment
        self.view.set_empty_text("Open a PDF to comment on", "Drop it here, or choose Browse… above.")

    def _undo_state(self):
        return self._doc_bytes()

    def _undo_restore(self, data):
        self._doc_from(data)
        self.sel_xref = 0
        self.refresh_list()
        self._select(0)

    # ------------------------------------------------------------ file
    def open_path(self, path):
        if not path or (path == self.path and self.doc):
            return
        if not self.keep_changes():
            self.file.restore()
            return
        if not os.path.isfile(path):
            self.file.restore()
            return
        doc, pw = open_with_password(self, path, need="modify")
        if doc is None:
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path, self.dirty = doc, pw, path, False
        self._undo_forget()
        self.file.accept(path)
        self.view.set_doc(doc)
        self.result.clear()
        self.refresh_list()

    def close_file(self):
        if not self.keep_changes():
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.path, self.dirty = None, "", False
        self._undo_forget()
        self.file.clear()
        self.view.set_doc(None)
        self.tree.clear()
        self.count.setText("")

    def keep_changes(self) -> bool:
        """Comments added and not saved: Save / Don't save / Cancel. True = go on."""
        if not (self.doc and self.dirty):
            return True
        a = QMessageBox.question(self, "Comment & mark up", "Save the comments you added?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if a == QMessageBox.Cancel:
            return False
        if a == QMessageBox.Save:
            return self.save()
        self.dirty = False
        return True

    def save(self, as_copy: bool = False) -> bool:
        if not self.doc:
            self.result.fail("Open a PDF first.")
            return False
        out = None
        if as_copy:
            out = _ask_save_path(self, self.path, "_reviewed")
            if not out:
                return False
        try:
            self.doc = pr.save(self.doc, self.path, out, self.password,
                               writer=save_live.writer(self, os.path.basename(out or self.path)))
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't save: {e}")
            return False
        self.dirty = False
        self.view.set_doc(self.doc, self.view.pno)
        self.refresh_list()
        if not out:
            self.file.accept(self.path)                       # (Phase 80: PDF Tools knows the file changed)
        self.result.done(f"Saved {os.path.basename(out or self.path)}", [out or self.path])
        return True

    # ------------------------------------------------------------ modes
    def set_mode(self, key: str):
        self.mode = key
        b = self.buttons.get(key)
        if b is not None and not b.isChecked():
            b.setChecked(True)
        mode = next((m for k, _l, _i, m, _t in _TOOLS if k == key), "click")
        c = self.view.canvas
        c.mode = mode
        c.stroke_color = _qcolor(self._rgb())
        if key != "select":
            self._select(0)
        tip = next((t for k, _l, _i, _m, t in _TOOLS if k == key), "")
        if key == "stamp":
            tip = f"Click where the “{self.stamp_word}” stamp goes, or drag a box for its size"
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(tip)

    def _stamp_mode(self, word: str):
        self.stamp_word = word
        self.stamp_b.setChecked(True)
        self.set_mode("stamp")
        self.view.canvas.mode = "draw"

    def _own_stamp(self):
        word, ok = QInputDialog.getText(self, "Your own stamp", "The words on the stamp:")
        if ok and word.strip():
            self._stamp_mode(word.strip()[:40])

    def _rgb(self):
        return pr.COLORS.get(self.colour.currentData(), pr.COLORS["Yellow"])

    def _colour_changed(self, _i):
        self.s.review_colour = self.colour.currentData()
        self.view.canvas.stroke_color = _qcolor(self._rgb())

    def _who(self) -> str:
        name = self.author.text().strip()
        self.s.review_author = name
        return name

    def _changed(self, msg: str = ""):
        self.dirty = True
        self.view.refresh()
        self.refresh_list()
        if msg:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText(msg)

    # ------------------------------------------------------------ adding
    def _page(self):
        return self.doc[self.view.pno] if self.doc else None

    def _words_of(self, a, b) -> list:
        """The page's words between two points, in reading order."""
        from .. import reader_core as rc
        if not self.doc:
            return []
        key = (id(self.doc), self.view.pno)
        if getattr(self, "_flow_words", (None,))[0] != key:
            self._flow_words = (key, rc.in_reading_order(self.doc[self.view.pno].get_text("words")))
        return rc.words_between(self._flow_words[1], (a.x, a.y), (b.x, b.y))

    def _words_drawn(self, words):
        page = self._page()
        if page is None:
            return
        if not words:
            scan = not page.get_text("words")
            self.result.fail("This page is a picture: its words can be marked once they are read – PDF Tools → OCR." if scan else
                             "Drag along the words you want to mark.")
            return
        self._remember()
        pr.add_markup(page, None, self.mode, self._rgb(), self._who(), words=words)
        self._changed()

    def _drawn(self, r):
        page = self._page()
        if page is None:
            return
        k, who, rgb = self.mode, self._who(), self._rgb()
        if k == "textbox":
            text, ok = spell_ui.ask_text(self, "Text box", "The text:")
            if ok and text.strip():
                self._remember()
                pr.add_textbox(page, r, text.strip(), rgb, who)
                self._changed()
        elif k in ("rect", "ellipse"):
            self._remember()
            pr.add_shape(page, r, k, rgb, who)
            self._changed()
        elif k == "stamp":
            self._remember()
            pr.add_stamp(page, r, self.stamp_word, who)
            self._changed()

    def _clicked(self, x, y):
        if not self.doc:
            return
        page = self._page()
        if self.mode == "note":
            text, ok = spell_ui.ask_text(self, "Note", "The note:")
            if ok and text.strip():
                self._remember()
                pr.add_note(page, (x, y), text.strip(), self._rgb(), self._who())
                self._changed()
        elif self.mode == "stamp":
            self._remember()
            pr.add_stamp(page, (x, y, x, y), self.stamp_word, self._who())
            self._changed()
        else:
            self._select(pr.at(self.doc, self.view.pno, x, y) or 0)

    def _line(self, p0, p1):
        page = self._page()
        if page is not None and self.mode in ("line", "arrow"):
            self._remember()
            pr.add_line(page, p0, p1, self._rgb(), self._who(), arrow=self.mode == "arrow")
            self._changed()

    def _stroke(self, pts):
        page = self._page()
        if page is not None:
            self._remember()
            pr.add_ink(page, [[(p.x, p.y) for p in pts]], self._rgb(), self._who())
            self._changed()

    # ------------------------------------------------------------ the list
    def refresh_list(self):
        self.tree.clear()
        if not self.doc:
            return
        items = pr.comments(self.doc)
        for c in items:
            it = self._row(None, c)
            for r in c.replies:
                self._row(it, r)
            it.setExpanded(True)
        done = sum(c.done for c in items)
        self.count.setText(f"{len(items)} comment{'s' if len(items) != 1 else ''}" +
                           (f" · {done} done" if done else "") + " · click one to go to it, double-click to edit")
        if self.sel_xref:
            self._mark_row(self.sel_xref)

    def _row(self, parent, c: pr.Comment) -> QTreeWidgetItem:
        label = pr.KIND_NAMES.get(c.kind, c.kind) + (f": {c.text}" if c.text else "")
        if c.done:
            label = "✓ " + label
        it = QTreeWidgetItem([str(c.page + 1), label.replace("\n", " "), c.author, c.date])
        it.setData(0, Qt.UserRole, (c.page, c.xref))
        it.setToolTip(1, c.text or label)
        if parent is None:
            self.tree.addTopLevelItem(it)
        else:
            parent.addChild(it)
        return it

    def _current(self):
        it = self.tree.currentItem()
        return it.data(0, Qt.UserRole) if it is not None else None

    def _picked(self, it, _col=0):
        pno, xref = it.data(0, Qt.UserRole)
        self.view.go(pno)
        self._select(xref)

    def _mark_row(self, xref: int):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for it in [top] + [top.child(j) for j in range(top.childCount())]:
                if it.data(0, Qt.UserRole)[1] == xref:
                    self.tree.setCurrentItem(it)
                    return

    def _select(self, xref: int):
        c = self.view.canvas
        self.sel_xref = xref
        if not xref or not self.doc:
            c.selected, c.movable = None, False
            c.update()
            return
        for a in self.doc[self.view.pno].annots() or []:
            if a.xref == xref:
                c.selected = fitz.Rect(a.rect)
                c.movable = a.type[1] not in ("Highlight", "Underline", "StrikeOut", "Squiggly")
                c.resizable = a.type[1] in ("Square", "Circle", "FreeText", "Stamp")
                break
        c.update()
        self._mark_row(xref)

    def _moved(self, r):
        if not (self.doc and self.sel_xref):
            return
        self._remember()
        try:
            pr.move(self.doc, self.view.pno, self.sel_xref, r)
        except pr.ReviewError as e:
            self._undo_list.pop()
            self.result.fail(str(e))
            return
        self._changed()
        self._select(self.sel_xref)

    def _reply(self):
        cur = self._current()
        if not cur or not self.doc:
            self.result.fail("Choose a comment in the list first.")
            return
        text, ok = spell_ui.ask_text(self, "Reply", "Your reply:")
        if ok and text.strip():
            pno, xref = cur
            top = self.tree.currentItem().parent()
            parent_xref = top.data(0, Qt.UserRole)[1] if top is not None else xref
            self._remember()
            pr.reply(self.doc, pno, parent_xref, text.strip(), self._who())
            self.sel_xref = parent_xref                       # (the comment stays the chosen one)
            self._changed("Reply added")

    def _edit_text(self, it, _col=0):
        if it is None or not self.doc:
            return
        pno, xref = it.data(0, Qt.UserRole)
        old = next((a.info.get("content", "") for a in self.doc[pno].annots() or [] if a.xref == xref), "")
        text, ok = spell_ui.ask_text(self, "Edit the comment", "The text:", old)
        if ok:
            self._remember()
            pr.set_text(self.doc, pno, xref, text)
            self.sel_xref = xref
            self._changed()

    def _toggle_done(self):
        cur = self._current()
        if not cur or not self.doc:
            return
        pno, xref = cur
        done = self.tree.currentItem().text(1).startswith("✓")
        self._remember()
        pr.set_done(self.doc, pno, xref, not done)
        self.sel_xref = xref
        self._changed("Not done" if done else "Marked done")

    def _delete(self):
        if not self.doc:
            return
        xref, pno = self.sel_xref, self.view.pno
        if not xref:
            cur = self._current()
            if not cur:
                return
            pno, xref = cur
        self._remember()
        pr.delete(self.doc, pno, xref)
        self._select(0)
        self._changed("Deleted")

    def _summary(self):
        if not self.doc:
            self.result.fail("Open a PDF first.")
            return
        out, _f = QFileDialog.getSaveFileName(
            self, "Comments summary", os.path.splitext(self.path)[0] + "_comments.pdf",
            "PDF (*.pdf);;Text (*.txt)")
        if not out:
            return
        pr.summary(self.doc, out, os.path.basename(self.path))
        self.result.done(f"Saved {os.path.basename(out)}", [out])


# ============================================================================ Fill & sign
class SignaturePad(QWidget):
    """Draw with the mouse (or a pen tablet)."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumSize(460, 170)
        self.strokes: list[list[QPointF]] = []
        self.setCursor(Qt.CrossCursor)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("background: white; border: 1px solid #c8c8d0;")

    def mousePressEvent(self, e):
        self.strokes.append([e.position()])

    def mouseMoveEvent(self, e):
        if self.strokes:
            self.strokes[-1].append(e.position())
            self.update()

    def mouseReleaseEvent(self, _e):
        self.changed.emit()

    def clear(self):
        self.strokes = []
        self.update()
        self.changed.emit()

    def _paint(self, p: QPainter, color=QColor(15, 25, 95), width=2.6):
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for s in self.strokes:
            if len(s) == 1:
                p.drawPoint(s[0])
            path = QPainterPath(s[0])
            for q in s[1:]:
                path.lineTo(q)
            p.drawPath(path)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setPen(QPen(QColor("#d0d0d8"), 1, Qt.DashLine))
        p.drawLine(20, self.height() - 40, self.width() - 20, self.height() - 40)
        self._paint(p)
        p.end()

    def png(self) -> bytes:
        if not any(len(s) > 1 for s in self.strokes):
            return b""
        k = 3
        img = QImage(self.width() * k, self.height() * k, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.scale(k, k)
        self._paint(p)
        p.end()
        return _trim_png(img)


def _trim_png(img: QImage) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    import numpy as np
    img = img.convertToFormat(QImage.Format_RGBA8888)
    w, h = img.width(), img.height()
    a = np.frombuffer(img.constBits(), np.uint8, count=img.bytesPerLine() * h).reshape(h, img.bytesPerLine())
    alpha = a[:, 3:w * 4:4]
    ys, xs = np.nonzero(alpha > 8)
    if len(xs):
        pad = 8
        img = img.copy(max(0, xs.min() - pad), max(0, ys.min() - pad),
                       min(w, xs.max() + pad) - max(0, xs.min() - pad), min(h, ys.max() + pad) - max(0, ys.min() - pad))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


SCRIPT_FONTS = ["Segoe Script", "Lucida Handwriting", "Ink Free", "Brush Script MT", "Freestyle Script",
                "Mistral", "Bradley Hand ITC", "Kristen ITC"]


def typed_png(text: str, family: str) -> bytes:
    f = QFont(family)
    f.setPixelSize(96)
    if family not in QFontDatabase.families():
        f.setItalic(True)
    from PySide6.QtGui import QFontMetrics
    fm = QFontMetrics(f)
    w, h = fm.horizontalAdvance(text) + 60, fm.height() + 40
    img = QImage(max(10, w), max(10, h), QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setFont(f)
    p.setPen(QColor(15, 25, 95))
    p.drawText(QRectF(0, 0, w, h), Qt.AlignCenter, text)
    p.end()
    return _trim_png(img)


class SignatureDialog(QDialog):
    """Your signature (or initials): draw, type or a picture of it on paper."""

    def __init__(self, kind: str = "signature", name: str = "", parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setWindowTitle("Your signature" if kind == "signature" else "Your initials")
        self.result_png = b""
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        # draw
        self.pad = SignaturePad()
        dw = QWidget()
        dl = QVBoxLayout(dw)
        dl.addWidget(QLabel("Sign with the mouse, a touchpad or a pen:", objectName="hint"))
        dl.addWidget(self.pad, 1)
        clr = QPushButton(theme.icon("eraser"), "Clear")
        clr.clicked.connect(self.pad.clear)
        dl.addWidget(clr, 0, Qt.AlignLeft)
        self.tabs.addTab(dw, "Draw")
        # type
        tw = QWidget()
        tl = QFormLayout(tw)
        initials = "".join(w[0] for w in name.split() if w)[:3].upper()
        self.typed = QLineEdit(name if kind == "signature" else initials)
        self.font = QComboBox()
        have = set(QFontDatabase.families())
        fams = [f for f in SCRIPT_FONTS if f in have] or [QFont().family()]
        self.font.addItems(fams)
        self.preview = QLabel(alignment=Qt.AlignCenter)
        self.preview.setMinimumHeight(110)
        self.typed.textChanged.connect(self._preview)
        self.font.currentIndexChanged.connect(self._preview)
        tl.addRow("Your name" if kind == "signature" else "Initials", self.typed)
        tl.addRow("Style", self.font)
        tl.addRow(self.preview)
        self.tabs.addTab(tw, "Type")
        # picture
        pw = QWidget()
        pl = QVBoxLayout(pw)
        pl.addWidget(QLabel("A photo or scan of your signature on white paper – the paper is taken away.",
                            objectName="hint", wordWrap=True))
        pick = QPushButton(theme.icon("image-outline"), "Choose a picture…")
        pick.clicked.connect(self._pick)
        pl.addWidget(pick, 0, Qt.AlignLeft)
        self.pic_prev = QLabel(alignment=Qt.AlignCenter)
        self.pic_prev.setMinimumHeight(120)
        pl.addWidget(self.pic_prev, 1)
        self.pic_png = b""
        self.tabs.addTab(pw, "Picture")
        lay.addWidget(self.tabs, 1)
        self.keep = QCheckBox("Keep it on this PC for next time")
        self.keep.setChecked(True)
        lay.addWidget(self.keep)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._preview()

    def _preview(self, *_a):
        t = self.typed.text().strip()
        if not t:
            self.preview.clear()
            return
        pm = QPixmap()
        pm.loadFromData(typed_png(t, self.font.currentText()))
        self.preview.setPixmap(pm.scaled(420, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _pick(self):
        p, _f = QFileDialog.getOpenFileName(self, "Your signature", "", "Pictures (*.png *.jpg *.jpeg *.webp *.bmp "
                                                                       "*.tif *.tiff)")
        if not p:
            return
        try:
            with open(p, "rb") as f:
                self.pic_png = pr.clean_signature_picture(f.read())
        except (OSError, pr.ReviewError) as e:
            QMessageBox.warning(self, "Signature", str(e))
            return
        pm = QPixmap()
        pm.loadFromData(self.pic_png)
        self.pic_prev.setPixmap(pm.scaled(420, 120, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _ok(self):
        tab = self.tabs.currentIndex()
        png = self.pad.png() if tab == 0 else typed_png(self.typed.text().strip(), self.font.currentText()) \
            if tab == 1 and self.typed.text().strip() else self.pic_png if tab == 2 else b""
        if not png:
            QMessageBox.information(self, "Signature", "Draw, type or choose your signature first.")
            return
        self.result_png = png
        if self.keep.isChecked():
            pr.save_signature(png, self.kind)
        self.accept()


DATE_FORMATS = [("%d/%m/%Y", "07/11/2026"), ("%d %b %Y", "7 Nov 2026"), ("%Y-%m-%d", "2026-11-07"),
                ("%m/%d/%Y", "11/07/2026")]


class _PreviewView(PdfView):
    """The page with the Fill & Sign items drawn on it (a one-page copy – the file is changed only on Save)."""

    def __init__(self, items_for):
        super().__init__()
        self.items_for = items_for

    def refresh(self):
        if self.doc and 0 <= self.pno < self.doc.page_count:
            tmp = pr.preview_page(self.doc, self.pno, self.items_for(self.pno))
            page = tmp[0]
            self.canvas.show_page(page, self.zoom_factor())
            tmp.close()


class FillSignTool(UndoSteps, Tool):
    key = "fillsign"

    def __init__(self, page):
        super().__init__(page)
        self.doc: fitz.Document | None = None
        self.path, self.password = "", ""
        self.items: list[pr.Item] = []
        self.sel = -1
        self.file = FileField()
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.view = _PreviewView(lambda pno: [it for it in self.items if it.page == pno])
        c = self.view.canvas
        c.clicked.connect(self._clicked)
        c.rect_moved.connect(self._moved)
        self.view.page_changed.connect(lambda _p: self._select(-1))
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QToolButton] = {}
        bar = []
        for key, label, icon, tip in (
                ("select", "Select", "cursor-default-outline", "Click something you placed to move or resize it"),
                ("text", "Text", "format-text", "Click where the text goes, then type"),
                ("date", "Date", "calendar-today", "Click where today's date goes"),
                ("check", "✓", "check", "Click to put a tick"),
                ("cross", "✗", "close", "Click to put a cross"),
                ("dot", "●", "circle-medium", "Click to put a dot"),
                ("signature", "Sign", "draw-pen", "Your signature – click where it goes"),
                ("initials", "Initials", "alpha-i-box-outline", "Your initials – click where they go")):
            b = QToolButton(icon=theme.icon(icon))
            if label in ("✓", "✗", "●"):
                b.setText(label)
                b.setToolButtonStyle(Qt.ToolButtonTextOnly)
            b.setToolTip({"✓": "Tick", "✗": "Cross", "●": "Dot"}.get(label, label))   # (Phase 88: short)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.clicked.connect(lambda _c=False, k=key: self.set_mode(k))
            self.group.addButton(b)
            self.buttons[key] = b
            bar.append(b)
        self.size = QDoubleSpinBox(minimum=6, maximum=48, value=12, decimals=0, suffix=" pt")
        self.size.setToolTip("Text size (and the size of ✓ ✗ ●)")
        self.colour = _colour_combo({"Blue ink": (0.05, 0.1, 0.45), "Black": (0.05, 0.05, 0.05)},
                                    getattr(self.s, "fill_colour", "Blue ink"))
        self.date_fmt = QComboBox()
        for fmt, example in DATE_FORMATS:
            self.date_fmt.addItem(time.strftime(fmt), fmt)
        self.date_fmt.setToolTip("How the date is written")
        bar += [self.size, self.colour, self.date_fmt]
        self.view.add_tools([_flow(bar)])
        self.mode = "select"
        self.buttons["select"].setChecked(True)
        self.list = QListWidget()
        self.list.itemClicked.connect(lambda it: self._go_item(self.list.row(it)))
        self.list.itemDoubleClicked.connect(lambda it: self._edit(self.list.row(it)))
        ed = QPushButton(theme.icon("pencil-outline"), "Change text…")
        ed.clicked.connect(lambda: self._edit(self.list.currentRow()))
        rm = QPushButton(theme.icon("delete-outline"), "Remove")
        rm.clicked.connect(self._remove)
        self.change_sig = QPushButton(theme.icon("draw-pen"), "Change my signature…")
        self.change_sig.clicked.connect(lambda: self._new_signature("signature"))
        self.flatten = QCheckBox("Write it into the page")
        self.flatten.setChecked(True)
        self.flatten.setToolTip("Write it into the page")
        self.save_b = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save signed copy",
                                  objectName="primary")
        self.save_b.clicked.connect(self.save)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>What you added</b>"))
        right.addWidget(self.list, 1)
        r1 = QHBoxLayout()
        r1.addWidget(ed)
        r1.addWidget(rm)
        r1.addStretch(1)
        right.addLayout(r1)
        right.addWidget(self.change_sig, 0, Qt.AlignLeft)
        right.addWidget(self.flatten)
        right.addWidget(self.save_b, 0, Qt.AlignRight)
        right.addWidget(QLabel("This adds a picture of your signature – for a signature that proves who signed and "
                               "that nothing changed after, use Sign digitally.", objectName="hint", wordWrap=True))
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(300)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(rw)
        split.setStretchFactor(0, 1)
        split.setSizes([780, 330])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(split, 1)
        lay.addWidget(self.result)
        QShortcut(QKeySequence.Delete, self, activated=self._remove, context=Qt.WidgetWithChildrenShortcut)
        self._undo_init()                                    # Phase 94: Ctrl+Z / Ctrl+Y
        self.view.set_empty_text("Open a PDF to fill in and sign", "Drop it here, or choose Browse… above.")

    # ------------------------------------------------------------ file
    def _undo_state(self):
        import copy
        return copy.deepcopy(self.items)

    def _undo_restore(self, items):
        self.items = items
        self._fill_list()
        self.view.refresh()
        self._select(-1)

    def open_path(self, path):
        if not path or (path == self.path and self.doc):
            return
        if not self.keep_changes():
            self.file.restore()
            return
        if not os.path.isfile(path):
            self.file.restore()
            return
        doc, pw = open_with_password(self, path, need="modify")
        if doc is None:
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path, self.items = doc, pw, path, []
        self.file.accept(path)
        self.view.set_doc(doc)
        self._fill_list()
        self.result.clear()

    def close_file(self):
        if not self.keep_changes():
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.path, self.items = None, "", []
        self.file.clear()
        self.view.set_doc(None)
        self._fill_list()

    def keep_changes(self) -> bool:
        if not (self.doc and self.items):
            return True
        a = QMessageBox.question(self, "Fill & sign", "Save a signed copy with what you added?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if a == QMessageBox.Cancel:
            return False
        if a == QMessageBox.Save:
            return self.save()
        self.items = []
        return True

    # ------------------------------------------------------------ placing
    def set_mode(self, key: str):
        self.mode = key
        b = self.buttons.get(key)
        if b is not None and not b.isChecked():
            b.setChecked(True)
        self.view.canvas.mode = "click"
        if key != "select":
            self._select(-1)
        if key in ("signature", "initials") and not pr.saved_signature(key):
            self._new_signature(key)

    def _new_signature(self, kind: str) -> bytes:
        dlg = SignatureDialog(kind, getattr(self.s, "display_name", "") or _author(self.s), self)
        return dlg.result_png if dlg.exec() else b""

    def _rgb(self):
        return {"Blue ink": (0.05, 0.1, 0.45), "Black": (0.05, 0.05, 0.05)}.get(self.colour.currentData(),
                                                                                (0.05, 0.1, 0.45))

    def _clicked(self, x, y):
        if not self.doc:
            return
        k = self.mode
        if k == "select":
            self._select(self._item_at(x, y))
            return
        size, rgb = float(self.size.value()), self._rgb()
        if k == "text":
            text, ok = spell_ui.ask_text(self, "Text", "Type it:")
            if not ok or not text.strip():
                return
            item = pr.Item(self.view.pno, "text", pr.default_rect("text", x, y, size, text=text.strip()),
                           text.strip(), size=size, color=rgb)
        elif k == "date":
            text = time.strftime(self.date_fmt.currentData())
            item = pr.Item(self.view.pno, "date", pr.default_rect("date", x, y, size, text=text), text, size=size,
                           color=rgb)
        elif k in ("check", "cross", "dot"):
            item = pr.Item(self.view.pno, k, pr.default_rect(k, x, y, size), size=size, color=rgb)
        else:
            png = pr.saved_signature(k) or self._new_signature(k)
            if not png:
                return
            item = pr.Item(self.view.pno, k, pr.default_rect(k, x, y, png=png), png=png)
        self._remember()
        self.items.append(item)
        self._fill_list()
        self.view.refresh()
        self._select(len(self.items) - 1)

    def _item_at(self, x, y) -> int:
        for i in range(len(self.items) - 1, -1, -1):
            it = self.items[i]
            if it.page == self.view.pno and fitz.Point(x, y) in fitz.Rect(it.rect) + (-3, -3, 3, 3):
                return i
        return -1

    def _select(self, i: int):
        c = self.view.canvas
        self.sel = i
        if 0 <= i < len(self.items) and self.items[i].page == self.view.pno:
            c.selected = fitz.Rect(self.items[i].rect)
            c.movable = True
            c.resizable = self.items[i].kind in ("signature", "initials", "check", "cross", "dot")
            self.list.setCurrentRow(i)
        else:
            c.selected, c.movable = None, False
        c.update()

    def _moved(self, r):
        if not 0 <= self.sel < len(self.items):
            return
        it = self.items[self.sel]
        self._remember()
        if it.kind in ("check", "cross", "dot"):                     # (kept square)
            s = max(r.width, r.height)
            r = fitz.Rect(r.x0, r.y0, r.x0 + s, r.y0 + s)
            it.size = s / 1.1
        elif it.kind in ("text", "date"):                            # (moved only: the size is the text size)
            old = fitz.Rect(it.rect)
            r = fitz.Rect(r.x0, r.y0, r.x0 + old.width, r.y0 + old.height)
        it.rect = tuple(r)
        self.view.refresh()
        self._select(self.sel)

    def _fill_list(self):
        self.list.clear()
        names = {"text": "Text", "date": "Date", "check": "✓", "cross": "✗", "dot": "●", "signature": "Signature",
                 "initials": "Initials"}
        for it in self.items:
            self.list.addItem(QListWidgetItem(f"p. {it.page + 1} · {names[it.kind]}"
                                              + (f": {it.text}" if it.text else "")))

    def _go_item(self, i: int):
        if 0 <= i < len(self.items):
            self.view.go(self.items[i].page)
            self._select(i)

    def _edit(self, i: int):
        if not 0 <= i < len(self.items) or self.items[i].kind not in ("text", "date"):
            return
        it = self.items[i]
        text, ok = spell_ui.ask_text(self, "Text", "Change it:", it.text)
        if ok and text.strip():
            self._remember()
            it.text = text.strip()
            r = fitz.Rect(it.rect)
            it.rect = pr.default_rect("text", r.x0, r.y0 + it.size * 0.8, it.size, text=it.text)
            self._fill_list()
            self.view.refresh()
            self._select(i)

    def _remove(self):
        i = self.sel if 0 <= self.sel < len(self.items) else self.list.currentRow()
        if 0 <= i < len(self.items):
            self._remember()
            del self.items[i]
            self._select(-1)
            self._fill_list()
            self.view.refresh()

    def save(self) -> bool:
        if not self.doc or not self.items:
            self.result.fail("Add something to the page first.")
            return False
        from .. import pdf_tools as pt
        out = pt.out_path(self.path, "_signed")
        try:
            doc = pt.open_pdf(self.path, self.password, need="modify")
            n = pr.place(doc, self.items, flatten=self.flatten.isChecked(), author=_author(self.s))
            pt.save(doc, out)
            doc.close()
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't save: {e}")
            return False
        self.items = []
        self._fill_list()
        self.view.refresh()
        self.result.done(f"Saved {os.path.basename(out)} – {n} item{'s' if n != 1 else ''} added", [out])
        return True


# ============================================================================ Bookmarks, links & more
class DocInfoTool(UndoSteps, Tool):
    key = "docinfo"

    def __init__(self, page):
        super().__init__(page)
        self.doc: fitz.Document | None = None
        self.path, self.password = "", ""
        self.dirty = False
        self.toc: list[list] = []
        self.file = FileField()
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.view = PdfView()
        self.view.page_changed.connect(lambda _p: self._fill_links())
        self.view.canvas.rect_drawn.connect(self._link_drawn)
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(False)                # (all five always in view)
        self.tabs.addTab(self._bookmarks_tab(), "Bookmarks")
        self.tabs.addTab(self._links_tab(), "Links")
        self.tabs.addTab(self._attach_tab(), "Files")
        self.tabs.setTabToolTip(2, "Files attached to the PDF")
        self.tabs.addTab(self._layers_tab(), "Layers")
        self.tabs.addTab(self._props_tab(), "Details")
        self.tabs.setTabToolTip(4, "The document's properties – title, author, how it opens – and what is inside")
        self.save_b = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save", objectName="primary")
        self.save_b.setToolTip("Save into the same file")
        self.save_b.clicked.connect(lambda: self.save())
        save_as = QPushButton("Save as…")
        save_as.clicked.connect(lambda: self.save(as_copy=True))
        right = QVBoxLayout()
        right.addWidget(self.tabs, 1)
        r = QHBoxLayout()
        r.addStretch(1)
        r.addWidget(save_as)
        r.addWidget(self.save_b)
        right.addLayout(r)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(380)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(rw)
        split.setStretchFactor(0, 1)
        split.setSizes([700, 420])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(split, 1)
        lay.addWidget(self.result)
        self.view.set_empty_text("Open a PDF", "Its bookmarks, links, attachments, layers and properties appear on "
                                               "the right.")
        self._undo_init()                                    # Phase 94: Ctrl+Z / Ctrl+Y

    def _undo_state(self):
        import copy
        return self._doc_bytes(), copy.deepcopy(self.toc)

    def _undo_restore(self, state):
        data, toc = state
        self._doc_from(data)
        self.toc = toc
        self._fill_bm()
        self._fill_links()
        self._fill_att()
        self._fill_layers()

    # ------------------------------------------------------------ tabs
    def _bookmarks_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.bm = QTreeWidget()
        self.bm.setHeaderLabels(["Bookmark", "Page"])
        self.bm.setColumnWidth(0, 230)
        self.bm.itemClicked.connect(lambda it, _c: self.view.go(self.toc[it.data(0, Qt.UserRole)][2] - 1))
        self.bm.itemDoubleClicked.connect(lambda _it, _c: self._bm_rename())
        lay.addWidget(self.bm, 1)
        row = QHBoxLayout()
        for icon, tip, fn in (("bookmark-plus-outline", "Add a bookmark to the page shown", self._bm_add),
                              ("pencil-outline", "Rename", self._bm_rename),
                              ("file-arrow-left-right-outline", "Point it at the page shown", self._bm_here),
                              ("arrow-up", "Move up", lambda: self._bm_move(-1)),
                              ("arrow-down", "Move down", lambda: self._bm_move(1)),
                              ("format-indent-increase", "Put it under the one above", lambda: self._bm_level(1)),
                              ("format-indent-decrease", "Bring it out one level", lambda: self._bm_level(-1)),
                              ("delete-outline", "Delete (and what is under it)", self._bm_delete)):
            b = QToolButton(icon=theme.icon(icon))
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        return w

    def _links_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("Links on the page shown:", objectName="hint"))
        self.links = QListWidget()
        lay.addWidget(self.links, 1)
        row = QHBoxLayout()
        self.link_b = QPushButton(theme.icon("link-plus"), "Add a link…")
        self.link_b.setCheckable(True)
        self.link_b.setToolTip("Add a link")
        self.link_b.toggled.connect(lambda on: setattr(self.view.canvas, "mode", "draw" if on else "click"))
        rm = QPushButton(theme.icon("link-off"), "Remove")
        rm.clicked.connect(self._link_remove)
        row.addWidget(self.link_b)
        row.addWidget(rm)
        row.addStretch(1)
        lay.addLayout(row)
        return w

    def _attach_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.att = QTreeWidget()
        self.att.setHeaderLabels(["File", "Size", "Note"])
        self.att.setRootIsDecorated(False)
        lay.addWidget(self.att, 1)
        row = QHBoxLayout()
        add = QPushButton(theme.icon("paperclip"), "Attach a file…")
        add.clicked.connect(self._att_add)
        out = QPushButton(theme.icon("content-save-outline"), "Save it…")
        out.clicked.connect(self._att_save)
        rm = QPushButton(theme.icon("delete-outline"), "Remove")
        rm.clicked.connect(self._att_remove)
        for b in (add, out, rm):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        return w

    def _layers_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("Ticked layers show when the file is opened (and printed):", objectName="hint",
                             wordWrap=True))
        self.layers = QListWidget()
        self.layers.itemChanged.connect(self._layer_ticked)
        lay.addWidget(self.layers, 1)
        self.no_layers = QLabel("This PDF has no layers.", objectName="hint")
        lay.addWidget(self.no_layers)
        return w

    def _props_tab(self):
        w = QWidget()
        f = QFormLayout(w)
        self.prop: dict[str, QLineEdit] = {}
        for k, label in (("title", "Title"), ("author", "Author"), ("subject", "Subject"), ("keywords", "Keywords"),
                         ("creator", "Made with")):
            e = QLineEdit()
            e.textEdited.connect(self._prop_edited)
            self.prop[k] = e
            f.addRow(label, e)
        self.layout_c = QComboBox()
        self.layout_c.addItem("(as it is)", "")
        for key, label in pr.LAYOUTS.items():
            self.layout_c.addItem(label, key)
        self.mode_c = QComboBox()
        self.mode_c.addItem("(as it is)", "")
        for key, label in pr.MODES.items():
            self.mode_c.addItem(label, key)
        self.layout_c.activated.connect(self._prop_edited)
        self.mode_c.activated.connect(self._prop_edited)
        self.mode_c.setToolTip("Opens with")
        f.addRow("Opens as", self.layout_c)
        f.addRow("Opens with", self.mode_c)
        self.info = QLabel("", objectName="hint", wordWrap=True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow(self.info)
        self.fonts = QListWidget()
        self.fonts.setMaximumHeight(120)
        f.addRow("Fonts", self.fonts)
        return w

    # ------------------------------------------------------------ file
    def open_path(self, path):
        if not path or (path == self.path and self.doc):
            return
        if not self.keep_changes():
            self.file.restore()
            return
        if not os.path.isfile(path):
            self.file.restore()
            return
        doc, pw = open_with_password(self, path, need="modify")
        if doc is None:
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path, self.dirty = doc, pw, path, False
        self._undo_forget()
        self.file.accept(path)
        self.view.set_doc(doc)
        self.load()
        self.result.clear()

    def close_file(self):
        if not self.keep_changes():
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.path, self.dirty = None, "", False
        self._undo_forget()
        self.file.clear()
        self.view.set_doc(None)
        self.load()

    def keep_changes(self) -> bool:
        if not (self.doc and self.dirty):
            return True
        a = QMessageBox.question(self, "Bookmarks, links & more", "Save your changes?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if a == QMessageBox.Cancel:
            return False
        if a == QMessageBox.Save:
            return self.save()
        self.dirty = False
        return True

    def save(self, as_copy: bool = False) -> bool:
        if not self.doc:
            self.result.fail("Open a PDF first.")
            return False
        out = None
        if as_copy:
            out = _ask_save_path(self, self.path, "_edited")
            if not out:
                return False
        try:
            self._apply_props()
            pr.set_bookmarks(self.doc, self.toc)
            self.doc = pr.save(self.doc, self.path, out, self.password,
                               writer=save_live.writer(self, os.path.basename(out or self.path)))
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't save: {e}")
            return False
        self.dirty = False
        self.view.set_doc(self.doc, self.view.pno)
        self.load()
        if not out:
            self.file.accept(self.path)                       # (Phase 80: PDF Tools knows the file changed)
        self.result.done(f"Saved {os.path.basename(out or self.path)}", [out or self.path])
        return True

    def load(self):
        self.toc = pr.bookmarks(self.doc) if self.doc else []
        self._fill_bm()
        self._fill_links()
        self._fill_att()
        self._fill_layers()
        self._fill_props()

    def _touch(self):
        self.dirty = True

    # ------------------------------------------------------------ bookmarks
    def _fill_bm(self, select: int = -1):
        self.bm.clear()
        stack: list[QTreeWidgetItem] = []
        for i, (lvl, title, pg) in enumerate(self.toc):
            it = QTreeWidgetItem([title, str(pg)])
            it.setData(0, Qt.UserRole, i)
            while len(stack) >= lvl:
                stack.pop()
            (stack[-1].addChild(it) if stack else self.bm.addTopLevelItem(it))
            stack.append(it)
            if i == select:
                self.bm.setCurrentItem(it)
        self.bm.expandAll()

    def _bm_index(self) -> int:
        it = self.bm.currentItem()
        return it.data(0, Qt.UserRole) if it is not None else -1

    def _span(self, i: int) -> int:
        """The bookmark and the ones under it: their count."""
        n = 1
        while i + n < len(self.toc) and self.toc[i + n][0] > self.toc[i][0]:
            n += 1
        return n

    def _bm_add(self):
        if not self.doc:
            return
        pg = self.view.pno + 1
        title, ok = QInputDialog.getText(self, "Bookmark", "Its name:", text=f"Page {pg}")
        if not ok or not title.strip():
            return
        i = self._bm_index()
        lvl = self.toc[i][0] if i >= 0 else 1
        at = i + self._span(i) if i >= 0 else len(self.toc)
        self._remember()
        self.toc.insert(at, [lvl, title.strip(), pg])
        self._touch()
        self._fill_bm(at)

    def _bm_rename(self):
        i = self._bm_index()
        if i < 0:
            return
        title, ok = QInputDialog.getText(self, "Bookmark", "Its name:", text=self.toc[i][1])
        if ok and title.strip():
            self._remember()
            self.toc[i][1] = title.strip()
            self._touch()
            self._fill_bm(i)

    def _bm_here(self):
        i = self._bm_index()
        if i >= 0 and self.doc:
            self._remember()
            self.toc[i][2] = self.view.pno + 1
            self._touch()
            self._fill_bm(i)

    def _bm_move(self, step: int):
        i = self._bm_index()
        if i < 0:
            return
        n = self._span(i)
        block = self.toc[i:i + n]
        lvl = self.toc[i][0]
        if step < 0:                                               # before the previous sibling (with its children)
            j = i - 1
            while j >= 0 and self.toc[j][0] > lvl:
                j -= 1
            if j < 0 or self.toc[j][0] != lvl:
                return
            new = self.toc[:j] + block + self.toc[j:i] + self.toc[i + n:]
            at = j
        else:                                                      # after the next sibling
            j = i + n
            if j >= len(self.toc) or self.toc[j][0] != lvl:
                return
            m = self._span(j)
            new = self.toc[:i] + self.toc[j:j + m] + block + self.toc[j + m:]
            at = i + m
        self._remember()
        self.toc = new
        self._touch()
        self._fill_bm(at)

    def _bm_level(self, step: int):
        i = self._bm_index()
        if i < 0:
            return
        n = self._span(i)
        lvl = self.toc[i][0]
        if step > 0 and (i == 0 or self.toc[i - 1][0] < lvl):
            return                                                 # (needs a bookmark above at its level)
        if step < 0 and lvl == 1:
            return
        self._remember()
        for k in range(i, i + n):
            self.toc[k][0] += step
        self._touch()
        self._fill_bm(i)

    def _bm_delete(self):
        i = self._bm_index()
        if i < 0:
            return
        self._remember()
        del self.toc[i:i + self._span(i)]
        self._touch()
        self._fill_bm(min(i, len(self.toc) - 1))

    # ------------------------------------------------------------ links
    def _fill_links(self):
        self.links.clear()
        c = self.view.canvas
        if not self.doc:
            c.overlays = []
            return
        found = pr.links(self.doc, self.view.pno)
        for ln in found:
            target = ln["uri"] if ln["kind"] == "web" else f"page {ln['page'] + 1}" if ln["page"] >= 0 else "other"
            it = QListWidgetItem(("🌐 " if ln["kind"] == "web" else "↪ ") + target)
            it.setData(Qt.UserRole, ln["xref"])
            self.links.addItem(it)
        c.overlays = [(ln["rect"], QColor(30, 120, 255, 40), QColor(30, 120, 255)) for ln in found]
        c.update()

    def _link_drawn(self, r):
        if not self.doc or not self.link_b.isChecked():
            return
        target, ok = QInputDialog.getText(self, "Link", "A web address (https://…), an e-mail (mailto:…) or a page "
                                                        "number:")
        self.link_b.setChecked(False)
        if not ok or not target.strip():
            return
        self._remember()
        try:
            pr.add_link(self.doc, self.view.pno, r, target)
        except pr.ReviewError as e:
            self.result.fail(str(e))
            return
        self._touch()
        self._fill_links()

    def _link_remove(self):
        it = self.links.currentItem()
        if it is None or not self.doc:
            return
        self._remember()
        pr.delete_link(self.doc, self.view.pno, it.data(Qt.UserRole))
        self._touch()
        self._fill_links()

    # ------------------------------------------------------------ attachments
    def _fill_att(self):
        from ..health import human
        self.att.clear()
        for a in pr.attachments(self.doc) if self.doc else []:
            it = QTreeWidgetItem([a["name"], human(a["size"]), a["desc"]])
            it.setData(0, Qt.UserRole, a["name"])
            self.att.addTopLevelItem(it)
        self.att.resizeColumnToContents(0)

    def _att_add(self):
        if not self.doc:
            return
        p, _f = QFileDialog.getOpenFileName(self, "Attach a file")
        if p:
            self._remember()
            pr.attach(self.doc, p)
            self._touch()
            self._fill_att()

    def _att_save(self):
        it = self.att.currentItem()
        if it is None or not self.doc:
            return
        name = it.data(0, Qt.UserRole)
        out, _f = QFileDialog.getSaveFileName(self, "Save the attachment",
                                              os.path.join(os.path.dirname(self.path), name))
        if out:
            pr.save_attachment(self.doc, name, out)
            self.result.done(f"Saved {os.path.basename(out)}", [out])

    def _att_remove(self):
        it = self.att.currentItem()
        if it is None or not self.doc:
            return
        self._remember()
        pr.remove_attachment(self.doc, it.data(0, Qt.UserRole))
        self._touch()
        self._fill_att()

    # ------------------------------------------------------------ layers
    def _fill_layers(self):
        self.layers.blockSignals(True)
        self.layers.clear()
        found = pr.layers(self.doc) if self.doc else []
        for lay_ in found:
            it = QListWidgetItem(lay_["name"])
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if lay_["on"] else Qt.Unchecked)
            it.setData(Qt.UserRole, lay_["xref"])
            self.layers.addItem(it)
        self.layers.blockSignals(False)
        self.no_layers.setVisible(bool(self.doc) and not found)

    def _layer_ticked(self, _it):
        if not self.doc:
            return
        on = [self.layers.item(i).data(Qt.UserRole) for i in range(self.layers.count())
              if self.layers.item(i).checkState() == Qt.Checked]
        off = [self.layers.item(i).data(Qt.UserRole) for i in range(self.layers.count())
               if self.layers.item(i).checkState() != Qt.Checked]
        self._remember()
        pr.set_layers(self.doc, on, off)
        self._touch()
        self.view.refresh()

    # ------------------------------------------------------------ properties
    def _fill_props(self):
        p = pr.properties(self.doc) if self.doc else {}
        for k, e in self.prop.items():
            e.setText(p.get(k, ""))
            e.setEnabled(self.doc is not None)
        self.layout_c.setCurrentIndex(max(0, self.layout_c.findData(p.get("layout", ""))))
        self.mode_c.setCurrentIndex(max(0, self.mode_c.findData(p.get("mode", ""))))
        self.fonts.clear()
        if not self.doc:
            self.info.setText("")
            return
        w, h = p["size"]
        self.info.setText(f"{p['pages']} page{'s' if p['pages'] != 1 else ''} · {w} × {h} pt "
                          f"({w * 25.4 / 72:.0f} × {h * 25.4 / 72:.0f} mm) · {p['version']}"
                          + (" · password protected" if p["encrypted"] else "")
                          + (f"\nCreated {p['created'][2:10]}" if p["created"].startswith("D:") else ""))
        for name, kind, emb in p["fonts"]:
            self.fonts.addItem(f"{name} (built into PDF readers)" if kind == "n/a" else
                               f"{name} ({kind}, {emb or 'not embedded'})")

    def _prop_edited(self, *_a):
        self._touch()

    def _apply_props(self):
        if not self.doc:
            return
        pr.set_properties(self.doc, {k: e.text() for k, e in self.prop.items()},
                          layout=self.layout_c.currentData() or "", mode=self.mode_c.currentData() or "")

