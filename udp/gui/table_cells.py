"""Phase 143 (the register part): pictures that become editable, and typing in a table on a PDF page.

`PictureTables` is a part of the PDF editor (pdf_page.EditTool): what the right-click menu offers for a picture – only
what fits it –, making a table of it, and the little box in which a cell is typed. Nobody leaves Rangvo for it.

Keys in a cell: Enter = right, on to the next cell to check (or the one below) · Tab / Shift+Tab = next / previous cell ·
Up / Down = the cell above / below · Esc = leave it as it was.
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading

import pymupdf as fitz
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPixmap
from PySide6.QtWidgets import QFileDialog, QFrame, QLabel, QLineEdit, QVBoxLayout

from .. import page_objects as po
from .. import page_table as tb
from .. import pdf_edit as pe
from .. import pdf_jobs
from . import theme
from .bridge import run_in_thread

log = logging.getLogger(__name__)
TO_CHECK = (255, 160, 40, 95)      # the orange over a cell to check – on the screen only
LOOK_SIDE = 800                 # pixels a picture is looked at with, to see what it is


class CellBox(QLineEdit):
    """The box a cell is typed in, right over the cell."""
    go = Signal(str)            # "next" | "back" | "up" | "down" | "enter" | "esc"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrame(False)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.hide()

    def focusNextPrevChild(self, _next):
        return False

    def keyPressEvent(self, e):
        k = e.key()
        way = {Qt.Key_Tab: "next", Qt.Key_Backtab: "back", Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Return: "enter",
               Qt.Key_Enter: "enter", Qt.Key_Escape: "esc"}.get(k)
        if way is None:
            super().keyPressEvent(e)
            return
        e.accept()
        self.go.emit(way)


class Piece(QFrame):
    """The piece of the photo a doubtful cell was read from, beside the cell."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.pic = QLabel()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(self.pic)
        self.hide()


class PictureTables:
    def _tables_ready(self) -> None:
        """Called once, when the editor's page exists."""
        self._cell = None                         # (TableItem, row, column) being typed in
        self._cell_was = ""
        self._photos: dict[str, QImage] = {}      # table id -> the photo it was made from (only while Rangvo is open)
        self._kinds: dict = {}
        self._table_stop = threading.Event()
        self._table_busy = False
        self._offer_t = QTimer(self, singleShot=True, interval=120)
        self._offer_t.timeout.connect(self._offer_now)
        self.cell_box = CellBox(self.view.canvas)
        self.cell_box.go.connect(self._cell_key)
        self.piece = Piece(self.view.canvas)
        self.view.canvas.touched.connect(self._table_touched)
        self.view.canvas.laid_out.connect(self._place_cell)

    # ------------------------------------------------------------- what is this picture?
    def _kind_key(self, item) -> tuple:
        return id(self.session), item.page, item.xref, item.inline, tuple(round(v) for v in item.rect)

    def _picture_kind(self, item) -> str:
        """"table" | "text" | "ink" | "photo" – looked at once, small, from the page as it is drawn."""
        key = self._kind_key(item)
        if key not in self._kinds:
            from .. import pic_table
            try:
                self._kind_is(key, pic_table.look(self._small_look(item)))
            except Exception:  # noqa: BLE001 – (then only what fits every picture is offered)
                log.exception("what kind of picture")
                self._kind_is(key, "photo")
        return self._kinds[key]

    def _small_look(self, item):
        """The picture as the page shows it, small."""
        import numpy as np
        r = fitz.Rect(item.rect)
        page = self.session.doc[item.page]
        clip = (r * page.rotation_matrix) & page.rect
        z = min(LOOK_SIDE / max(1.0, clip.width, clip.height), max(1.0, item.width / max(1.0, r.width)))
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=clip, alpha=False)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()

    def _kind_is(self, key: tuple, kind: str) -> None:
        self._kinds[key] = kind
        while len(self._kinds) > 60:
            self._kinds.pop(next(iter(self._kinds)))

    def _page_picture(self):
        """The picture a scanned page consists of (a photo opened on its own is such a page), or None."""
        try:
            return next((i for i in pe.images(self.session.doc, self.view.pno) if self._backdrop(i)), None)
        except Exception:  # noqa: BLE001
            return None

    def _offer_table(self) -> None:
        """The button in the bar above a scanned page – a moment later the first time, so the page shows first."""
        it = self._page_picture()
        known = self._kinds.get(self._kind_key(it)) if it is not None else "none"
        self.table_b.setVisible(known == "table")
        if known is None:
            self._offer_t.start()

    def _offer_now(self) -> None:
        if not self.session or not self.scan_bar.isVisible():
            return
        it = self._page_picture()
        if it is None or self._kind_key(it) in self._kinds:
            self.table_b.setVisible(it is not None and self._kinds[self._kind_key(it)] == "table")
            return
        # 31 Dec 2026: on the owner's PC this look held a scan's page up for 200 ms: after the search for its parts, and in a thread
        if po.searching(self.session.doc, self.view.pno):
            self._offer_t.start()
            return
        from .. import pic_table
        key = self._kind_key(it)
        try:
            rgb = self._small_look(it)
        except Exception:  # noqa: BLE001
            self._kind_is(key, "photo")
            return

        def done(kind) -> None:
            if key not in self._kinds:
                self._kind_is(key, kind if isinstance(kind, str) and kind in ("table", "text", "ink", "photo") else "photo")
            try:
                self._offer_now()
            except RuntimeError:                             # (the window was closed meanwhile)
                pass
        run_in_thread(lambda: pic_table.look(rgb), done, done)

    def _make_page_table(self) -> None:
        it = self._page_picture()
        if it is not None and not self._scan_busy:
            self._make_table(it)

    def _picture_entries(self, m, item) -> None:
        """The first entries of a picture's right-click menu: what a person may want from this kind of picture."""
        kind = self._picture_kind(item)
        if kind in ("table", "text"):
            m.addAction(theme.icon("text-recognition"), "Edit the text, same look", lambda: self._edit_in_picture(item))
        if kind == "table":
            m.addAction(theme.icon("table"), "Make a clean table", lambda: self._make_table(item))
        if kind == "photo":
            m.addAction(theme.icon("auto-fix"), "Black and white", lambda: self._clean_picture(item, "bw"))
        else:
            c = m.addMenu(theme.icon("auto-fix"), "Clean up")
            c.addAction("Remove the paper", lambda: self._clean_picture(item, "paper"))
            c.addAction("Black and white", lambda: self._clean_picture(item, "bw"))
            if kind != "ink":
                c.addAction("Straighten", lambda: self._clean_picture(item, "straight"))
        s = m.addMenu(theme.icon("content-save-outline"), "Save as")
        if kind == "table":
            s.addAction("Excel…", lambda: self._picture_to(item, "xlsx"))
            s.addAction("Word…", lambda: self._picture_to(item, "docx"))
        s.addAction("Picture…", lambda: self._save_picture(item))

    def _table_entries(self, m, item) -> None:
        at = getattr(self, "_menu_point", None)
        place = self._place_at(item, *at) if at else None
        if item.doubts:
            m.addAction(theme.icon("check"), f"Next cell to check ({item.doubts})", lambda: self._next_doubt(item))
        if place is not None and not isinstance(place[0], str):
            r = place[0]
            m.addAction(theme.icon("plus"), "Add a row below", lambda: self._row(item, "add", r + 1))
            m.addAction(theme.icon("plus"), "Add a row above", lambda: self._row(item, "add", r))
            m.addAction(theme.icon("minus"), "Delete this row", lambda: self._row(item, "delete", r))
        s = m.addMenu(theme.icon("content-save-outline"), "Save as")
        s.addAction("Excel…", lambda: self._table_to(item, "xlsx"))
        s.addAction("Word…", lambda: self._table_to(item, "docx"))

    # ------------------------------------------------------------- typing in the picture itself
    def _edit_in_picture(self, item, then=None) -> None:
        """The picture is read where it lies; a double-click on a word then types in it, in its own look."""
        self._read_scan(tuple(item.rect), then=then, picture=True)

    def _unread_picture(self) -> bool:
        """A double-click on a picture with writing in it that wasn't read yet."""
        it = self.sel
        if not isinstance(it, pe.ImageItem) or self._click_at is None or self._scan_busy or self._cropping or self._picking \
                or self.modes.checkedId() != 0 or self._backdrop(it):
            return False
        r = fitz.Rect(it.rect)
        if any(b.scan and r.contains(fitz.Point(b.rect[0], b.rect[1])) for b in pe.text_blocks(self.session.doc, it.page)):
            return False
        return self._picture_kind(it) in ("table", "text")

    def _line_near(self, x: float, y: float) -> tuple:
        """The middle of the recognised text at a point of a picture, or of the nearest one in the same row (a number
        stands at one end of its cell, the click lands at the other)."""
        best, how = (x, y), 60.0
        for b in pe.text_blocks(self.session.doc, self.view.pno):
            r = fitz.Rect(b.rect)
            if not b.scan or b.curve or not r.y0 - 0.4 * r.height <= y <= r.y1 + 0.4 * r.height:
                continue
            d = max(r.x0 - x, 0.0, x - r.x1)
            if d < how:
                best, how = ((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2), d
        return best

    # ------------------------------------------------------------- a clean table
    def _table_from(self, item, busy: str, then) -> None:
        """The picture's table read in the helper process; then(table, the picture's bytes) on this thread."""
        if self._table_busy or not self.session:
            return
        if self._pending():
            self._apply_text()
        session = self.session
        try:
            raw = pe.image_bytes(session.doc, item)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't read the picture: {e}")
            return
        turned = session.doc[item.page].rotation
        fd, tmp = tempfile.mkstemp(suffix=".png", prefix="udp_table_")
        os.close(fd)
        langs = list(self.s.scan_languages or ["auto"])
        self._table_stop.clear()
        self._table_busy = True
        self.result.stop_ev = self._table_stop

        def work():
            try:
                self._write_upright(raw, tmp, turned)
                got = pdf_jobs.run("picture_table", progress=self.prog, stop=self._table_stop, path=tmp, languages=langs)
                img = QImage(tmp)
                return got, img
            finally:
                pe._silent_remove(tmp)

        def ok(res):
            self._table_busy = False
            if self.session is not session:
                self.result.fail("The file was closed meanwhile – nothing was changed.")
                return
            then(res[0], res[1])

        def bad(msg):
            self._table_busy = False
            stopped = "stopped" in str(msg).lower()
            self.result.fail("Stopped – nothing was changed." if stopped else
                             "No table was found in this picture – nothing was changed." if "No table" in str(msg) else str(msg))
        self.result.busy(busy, True)
        run_in_thread(work, ok, bad)

    @staticmethod
    def _write_upright(raw: bytes, out: str, turned: int) -> None:
        """The picture as it is seen: on a turned page the picture is turned with it; what is see-through is white."""
        import io

        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
        im = im.convert("RGB")
        if turned % 360:
            im = im.rotate(-turned, expand=True)
        im.save(out, "PNG", compress_level=1)

    def _make_table(self, item) -> None:
        def then(got, img):
            doc, pno = self.session.doc, item.page
            whole = self._backdrop(item)
            m = dict(got)
            for r, boxes in zip(m["rows"], got["boxes"]):
                for c, b in zip(r["cells"], boxes):
                    if b and c.get("q"):
                        c["b"] = b
            rect = fitz.Rect(item.rect)
            sheet = (doc[pno].rect * doc[pno].derotation_matrix).normalize()
            if whole or rect.width > 0.95 * sheet.width:    # (the scanned page itself: a sheet has margins)
                rect = (sheet if whole else rect) & (sheet + (36, 36, -36, -36))
            made: list = []

            def go():
                po.remove(doc, item)
                made.append(tb.put(doc, pno, rect, m))
            if not self._change(go, "Table made"):
                return
            t = made[0]
            self._photos[tb.model(doc, t)["id"]] = img
            if self.view.pno != pno:
                self.view.go(pno)
            self._select(self._same_table(t) or t, apply=False)
            self.result.done(self._table_said(got, t), [])
            if t.doubts:
                self._next_doubt(self.sel)
        self._table_from(item, "Reading the table…", then)

    @staticmethod
    def _table_said(got: dict, t) -> str:
        n = len(got["rows"])
        out = got.get("left_out") or {}
        left = [f"{k} {one if k == 1 else many}" for k, one, many in
                ((out.get("crossed", 0), "crossed-out row", "crossed-out rows"), (out.get("empty", 0), "empty row", "empty rows"),
                 (out.get("marks", 0), "row with only a mark", "rows with only a mark")) if k]
        return f"Table made: {n} rows" + (f", {t.doubts} orange cell{'s' if t.doubts != 1 else ''} to check" if t.doubts else "") + \
            (f". Left out: {', '.join(left)}" if left else "") + ". Ctrl+Z brings the picture back."

    def _say(self, text: str) -> None:
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(text)

    def _same_table(self, item):
        """The table as it is now (after a change the page's things are found again)."""
        try:
            return next((t for t in tb.tables(self.session.doc, item.page) if t.xref == item.xref), None)
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------- a cell
    def _place_at(self, item, x: float, y: float):
        """(row, column, box) under a point of the page."""
        try:
            p = fitz.Point(x, y)
            return next((q for q in tb.places(tb.model(self.session.doc, item)) if q[2].contains(p)), None)
        except Exception:  # noqa: BLE001
            return None

    def _table_touched(self, x: float, y: float) -> None:
        """A click (no drag) on the selected table: that cell opens."""
        if isinstance(self.sel, po.TableItem) and self.session and self.modes.checkedId() == 0 and not self._picking:
            self._leave_cell()
            item = self._same_table(self.sel)
            place = self._place_at(item, x, y) if item else None
            if place:
                self._open_cell(item, place[0], place[1])

    def _open_cell(self, item, r, c) -> None:
        m = tb.model(self.session.doc, item)
        cell = tb.cell_of(m, r, c)
        self._cell = (item, r, c)
        self._cell_was = cell.get("t", "")
        self.cell_box.setText(self._cell_was)
        self.cell_box.setAlignment({"center": Qt.AlignHCenter, "right": Qt.AlignRight}.get(cell.get("al"), Qt.AlignLeft) |
                                   Qt.AlignVCenter)
        self._cell_bold = bool(cell.get("b") if isinstance(r, str) else m["rows"][r].get("head"))
        self._cell_doubt = bool(cell.get("q"))
        self._cell_photo = self._photos.get(m.get("id", "")), cell.get("b")
        self._place_cell()
        self.cell_box.show()
        self.cell_box.raise_()
        self.cell_box.setFocus()
        self.cell_box.selectAll()
        QTimer.singleShot(0, self._show_cell)

    def _show_cell(self) -> None:
        """The cell (and the photo's piece under it) scrolled into view."""
        if self._cell is not None and self.cell_box.isVisible():
            q = self.cell_box.geometry()
            at = self.view.canvas.mapTo(self.view.sheet, q.center())
            self.view.area.ensureVisible(at.x(), at.y(), 60, 130)

    def _place_cell(self) -> None:
        """The box (and the photo's piece) over the cell – again after a zoom."""
        if self._cell is None or not self.session:
            self.cell_box.hide()
            self.piece.hide()
            return
        item, r, c = self._cell
        if item.page != self.view.pno:
            self.cell_box.hide()
            self.piece.hide()
            return
        try:
            m = tb.model(self.session.doc, item)
            box = next(q[2] for q in tb.places(m) if q[0] == r and q[1] == c)
        except Exception:  # noqa: BLE001 – (undone under us)
            self._drop_cell()
            return
        canvas = self.view.canvas
        q: QRectF = canvas.disp(box)
        f = QFont("Arial")
        f.setPixelSize(max(7, round(float(m.get("size", 9)) * self.view.zoom_factor())))
        f.setBold(self._cell_bold)
        self.cell_box.setFont(f)
        want = self.cell_box.fontMetrics().horizontalAdvance(self.cell_box.text()) + 18
        w = min(max(q.width() + 2, want if want > q.width() else 0), canvas.width() - q.left() - 2)
        self.cell_box.setGeometry(round(q.left()) - 1, round(q.top()) - 1, round(max(24, w)), round(max(16, q.height() + 2)))
        warn = "#f0932b" if self._cell_doubt else theme.ACCENT
        self.cell_box.setStyleSheet(f"QLineEdit {{ background: #ffffff; color: #000000; border: 2px solid {warn}; border-radius: 0; "
                                    f"padding: 0 2px; selection-background-color: {theme.ACCENT}; }}")
        self._place_piece(q)

    def _place_piece(self, q: QRectF) -> None:
        img, b = self._cell_photo
        if img is None or img.isNull() or not b or not self._cell_doubt:
            self.piece.hide()
            return
        x0, y0, x1, y1 = b
        pad = max(4, (y1 - y0) // 6)
        cut = img.copy(max(0, x0 - pad), max(0, y0 - pad), x1 - x0 + 2 * pad, y1 - y0 + 2 * pad)
        tall = min(96, max(46, round(q.height() * 1.6)))
        pm = QPixmap.fromImage(cut).scaledToHeight(tall, Qt.SmoothTransformation)
        if pm.width() > 420:
            pm = pm.scaledToWidth(420, Qt.SmoothTransformation)
        self.piece.pic.setPixmap(pm)
        self.piece.adjustSize()
        canvas = self.view.canvas
        x = min(max(2, round(q.left())), max(2, canvas.width() - self.piece.width() - 2))
        y = round(q.bottom()) + 5
        if y + self.piece.height() > canvas.height():
            y = round(q.top()) - self.piece.height() - 5
        self.piece.move(x, max(0, y))
        self.piece.show()
        self.piece.raise_()

    def _cell_changed(self) -> bool:
        return self._cell is not None and self.cell_box.text().strip() != self._cell_was.strip()

    def _drop_cell(self) -> None:
        self._cell = None
        self.cell_box.hide()
        self.piece.hide()

    def _leave_cell(self, right: bool = False) -> bool:
        """The cell is written to the page when it was changed (one Undo step). right: the user says it is right."""
        if self._cell is None:
            return True
        item, r, c = self._cell
        text = self.cell_box.text().strip()
        changed = self._cell_changed()
        doubt = self._cell_doubt
        self._drop_cell()
        if not self.session or not (changed or (right and doubt)):
            return True
        doc = self.session.doc
        self.session.checkpoint()
        try:
            m = tb.model(doc, item)
            tb.set_text(m, r, c, text)
            tb.cell_of(m, r, c).pop("b", None)
            new = tb.update(doc, item, m)
        except Exception as e:  # noqa: BLE001
            self.session.rollback()
            self.view.refresh()
            self.result.fail(str(e))
            return False
        if isinstance(self.sel, po.TableItem) and self.sel.xref == item.xref:
            self.sel = new
            self.view.canvas.selected = fitz.Rect(new.rect)
        for li, o in list(self._object_rows()):          # (the list On this page counts the cells to check too)
            if isinstance(o, po.TableItem) and o.xref == item.xref:
                self._objs[li.data(Qt.UserRole)] = new
                li.setText(po.label(new))
        self.view.refresh()
        self._overlays()
        self._update_buttons()
        n = new.doubts
        self._say((f"{n} orange cell{'s' if n != 1 else ''} left to check." if n else "Every cell is checked.")
                  if doubt else "Changed – press Save to keep it.")
        return True

    def _cell_key(self, way: str) -> None:
        if self._cell is None:
            return
        item, r, c = self._cell
        doubt = self._cell_doubt
        if way == "esc":
            self._drop_cell()
            self.view.canvas.setFocus()
            return
        if not self._leave_cell(right=way == "enter"):
            return
        item = self._same_table(item)
        if item is None:
            return
        m = tb.model(self.session.doc, item)
        order = [(q[0], q[1]) for q in tb.places(m)]
        at = order.index((r, c))
        if way == "enter" and doubt:
            to = self._doubt_after(m, order, at)
            if to is None:
                self.view.canvas.setFocus()
                return
        elif way == "next":
            to = order[at + 1] if at + 1 < len(order) else None
        elif way == "back":
            to = order[at - 1] if at else None
        else:
            step = -1 if way == "up" else 1
            to = (r + step, c) if not isinstance(r, str) and 0 <= r + step < len(m["rows"]) else None
            while to is not None and to[1] > 0 and m["rows"][to[0]]["cells"][to[1]].get("skip"):
                to = (to[0], to[1] - 1)
        if to is None:
            self.view.canvas.setFocus()
            return
        self._open_cell(item, *to)

    @staticmethod
    def _doubt_after(m, order, at: int):
        for k in range(1, len(order) + 1):
            r, c = order[(at + k) % len(order)]
            if tb.cell_of(m, r, c).get("q"):
                return r, c
        return None

    def _next_doubt(self, item) -> None:
        item = self._same_table(item) if item is not None else None
        if item is None:
            return
        m = tb.model(self.session.doc, item)
        order = [(q[0], q[1]) for q in tb.places(m)]
        at = -1
        if self._cell is not None and self._cell[0].xref == item.xref and self._cell[1:] in order:
            at = order.index(self._cell[1:])
        self._leave_cell()
        to = self._doubt_after(m, order, at)
        if to is not None:
            self._open_cell(self._same_table(item), *to)

    def _table_overlays(self) -> None:
        """The cells to check, orange – on the screen only, never in the PDF."""
        if not self.session:
            return
        c = self.view.canvas
        for t in tb.tables(self.session.doc, self.view.pno):
            if not t.doubts:
                continue
            m = tb.model(self.session.doc, t)
            for r, col, box in tb.places(m):
                if tb.cell_of(m, r, col).get("q"):
                    c.overlays.append((box, QColor(*TO_CHECK), None))

    def _row(self, item, what: str, at: int) -> None:
        doc = self.session.doc

        def go():
            m = tb.model(doc, item)
            (tb.add_row if what == "add" else tb.delete_row)(m, at)
            tb.update(doc, item, m)
        if self._change(go, "Row added" if what == "add" else "Row deleted"):
            now = self._same_table(item)
            self._select(now, apply=False)
            if what == "add" and now is not None:
                self._open_cell(now, at, 0)

    # ------------------------------------------------------------- Save as
    def _ask_name(self, title: str, ext: str) -> str:
        base = os.path.splitext(self.session.path or "table")[0]
        start = self.default_out(base + ext, " – table" if ext != ".png" else " – picture", ext) if base else "table" + ext
        kinds = {".xlsx": "Excel workbook (*.xlsx)", ".docx": "Word document (*.docx)", ".png": "Picture (*.png)",
                 ".jpg": "Picture (*.jpg)"}
        p, _ = QFileDialog.getSaveFileName(self, title, start, kinds[ext])
        return p if not p or p.lower().endswith(ext) else p + ext

    def _write_table(self, m: dict, kind: str, out: str) -> None:
        n = tb.doubts(m)

        def ok(_p):
            self.result.done(f"Saved {os.path.basename(out)}" + (f" – {n} cell{'s' if n != 1 else ''} to check "
                                                                 f"{'are' if n != 1 else 'is'} orange in it" if n else ""), [out])

        def bad(msg):
            busy = "Permission" in str(msg)
            self.result.fail(f"Can't write {os.path.basename(out)} – it is open in another program." if busy else str(msg))
        run_in_thread(lambda: (tb.to_xlsx if kind == "xlsx" else tb.to_docx)(m, out), ok, bad)

    def _table_to(self, item, kind: str) -> None:
        self._leave_cell()
        out = self._ask_name("Save the table", "." + kind)
        if out:
            self._write_table(tb.model(self.session.doc, self._same_table(item) or item), kind, out)

    def _picture_to(self, item, kind: str) -> None:
        out = self._ask_name("Save the table", "." + kind)
        if out:
            def then(got, _img):
                m = {k: v for k, v in got.items() if k != "boxes"}
                for ln in m.get("above", []):
                    if ln.get("k", 1) >= 1.25:
                        ln["b"], ln["al"] = 1, "center"
                self._write_table(m, kind, out)
            self._table_from(item, "Reading the table…", then)

    def _save_picture(self, item) -> None:
        try:
            raw = pe.image_bytes(self.session.doc, item)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't read the picture: {e}")
            return
        ext = ".jpg" if raw[:3] == b"\xff\xd8\xff" else ".png"
        out = self._ask_name("Save the picture", ext)
        if not out:
            return
        try:
            if raw[:4] != b"\x89PNG" and ext == ".png":
                import io

                from PIL import Image
                Image.open(io.BytesIO(raw)).save(out, "PNG")
            else:
                with open(out, "wb") as f:
                    f.write(raw)
            self.result.done(f"Saved {os.path.basename(out)}", [out])
        except OSError as e:
            self.result.fail(f"Can't write {os.path.basename(out)}: {e}")

    # ------------------------------------------------------------- Clean up
    def _clean_picture(self, item, what: str) -> None:
        """Worked out beside the window; one Undo step. The picture keeps its place and width."""
        if not self.session or self._table_busy:
            return
        session, kind = self.session, self._picture_kind(item)
        try:
            raw = pe.image_bytes(session.doc, item)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't read the picture: {e}")
            return
        self._table_busy = True
        done = {"paper": "Paper removed", "bw": "Black and white", "straight": "Straightened"}[what]

        def work():
            from .. import pic_clean
            png = pic_clean.remove_paper(raw) if what == "paper" else pic_clean.straighten(raw) if what == "straight" else \
                pic_clean.black_white(raw, kind != "photo")
            return pe._picture_from_png(png) if png else None

        def ok(pic):
            self._table_busy = False
            if pic is None:
                self.result.clear()
                self.result.done("This picture is straight already.", [])
                return
            if self.session is not session:
                self.result.fail("The file was closed meanwhile – nothing was changed.")
                return
            r = fitz.Rect(item.rect)
            if abs(pic.width / pic.height * item.height / max(1, item.width) - 1) > 0.004:   # (cut or turned: another shape)
                turned = session.doc[item.page].rotation % 180 == 90
                pw, ph = (pic.height, pic.width) if turned else (pic.width, pic.height)
                k = min(r.width / pw, r.height * 1.15 / ph)
                r = fitz.Rect(r.x0, r.y0, r.x0 + pw * k, r.y0 + ph * k)

            def go():
                pe._remove_one(session.doc, item)
                pe.place_picture(session.doc, item.page, r, pic, keep_proportion=False)
            self.result.clear()
            if self._change(go, done):
                self._reselect_at(r)

        def bad(msg):
            self._table_busy = False
            self.result.fail(str(msg))
        self.result.busy({"paper": "Removing the paper…", "bw": "Making it black and white…",
                          "straight": "Straightening…"}[what])
        run_in_thread(work, ok, bad)
