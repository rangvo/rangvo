"""Crop page, in the PDF editor (30 Dec 2026): a frame on the open page and its choices in the panel at the right. Nothing is
saved under another name and no other page opens – the page that is open becomes what is inside the frame, one Undo step.
The work itself: udp/page_crop.py."""
from __future__ import annotations

import logging

import pymupdf as fitz
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton,
                               QRadioButton, QToolButton, QVBoxLayout, QWidget)

from .. import page_crop as pc
from . import theme

log = logging.getLogger(__name__)
UNITS = (("mm", 1.0), ("cm", 10.0), ("in", 25.4))
AWAY = 60                    # more pages than this are cropped in the helper process, so the window never waits


class PageCrop:
    """Mixed into the editor (EditTool)."""
    _page_crop = None         # while cropping: {"rows": the pages picked, "zoom": the zoom to go back to}
    _crop_going = False       # … and while the helper process works

    # ------------------------------------------------------------- the panel
    def _page_crop_props(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(QLabel("<b>Crop page</b>"))
        self.pc_shape = QComboBox()
        self.pc_shape.setToolTip("Shape of the page")
        self.pc_shape.setMaxVisibleItems(30)
        for s in pc.SHAPES:
            if s is None:
                self.pc_shape.insertSeparator(self.pc_shape.count())
            else:
                self.pc_shape.addItem(s[1], s[0])
        self.pc_shape.currentIndexChanged.connect(self._pc_shape_changed)
        lay.addWidget(self.pc_shape)
        self.pc_own = QWidget()
        own = QHBoxLayout(self.pc_own)
        own.setContentsMargins(0, 0, 0, 0)
        own.setSpacing(4)
        self.pc_w = QDoubleSpinBox(minimum=1, maximum=5000, decimals=1, value=100)
        self.pc_h = QDoubleSpinBox(minimum=1, maximum=5000, decimals=1, value=150)
        self.pc_w.setToolTip("Width")
        self.pc_h.setToolTip("Height")
        self.pc_unit = QComboBox()
        for name, k in UNITS:
            self.pc_unit.addItem(name, k)
        self.pc_unit.setToolTip("Unit")
        self._pc_k = 1.0
        for sp in (self.pc_w, self.pc_h):
            sp.setKeyboardTracking(False)
            sp.valueChanged.connect(self._pc_place)
        self.pc_unit.currentIndexChanged.connect(self._pc_unit_changed)
        own.addWidget(self.pc_w, 1)
        own.addWidget(QLabel("×"))
        own.addWidget(self.pc_h, 1)
        own.addWidget(self.pc_unit)
        lay.addWidget(self.pc_own)
        self.pc_turn = QWidget()
        row = QHBoxLayout(self.pc_turn)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.pc_up, self.pc_side = QToolButton(), QToolButton()
        self.pc_way = QButtonGroup(w)
        for b, text, tip in ((self.pc_up, "Upright", "Taller than wide"), (self.pc_side, "Sideways", "Wider than tall")):
            b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(True)
            self.pc_way.addButton(b)
            row.addWidget(b)
        row.addStretch()
        self.pc_way.buttonClicked.connect(self._pc_place)
        lay.addWidget(self.pc_turn)
        self.pc_ink = QPushButton("Take off the empty border")
        self.pc_ink.setToolTip("Put the frame round what is on the page")
        self.pc_ink.clicked.connect(self._pc_ink)
        lay.addWidget(self.pc_ink)
        self.pc_real = QCheckBox("Make it real paper size")
        self.pc_real.setChecked(True)
        self.pc_real.setToolTip("The page prints at exactly this size")
        self.pc_real.toggled.connect(self._pc_say)
        lay.addWidget(self.pc_real)
        self.pc_size = QLabel("", objectName="hint", wordWrap=True)
        lay.addWidget(self.pc_size)
        self.pc_which = QButtonGroup(w)
        self.pc_this = QRadioButton("This page")
        self.pc_some = QRadioButton("Selected pages")
        self.pc_all = QRadioButton("All pages")
        self.pc_pages = QWidget()
        pl = QVBoxLayout(self.pc_pages)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(4)
        for b in (self.pc_this, self.pc_some, self.pc_all):
            self.pc_which.addButton(b)
            pl.addWidget(b)
        lay.addWidget(self.pc_pages)
        self.pc_good = QCheckBox("Remove the rest for good")
        self.pc_good.setToolTip("Off: the rest is only hidden")
        lay.addWidget(self.pc_good)
        self.pc_apply = QPushButton(theme.icon("check", "ON_ACCENT"), "Crop page", objectName="primary")
        self.pc_apply.setToolTip("Crop (Enter)")
        self.pc_apply.clicked.connect(self._apply_page_crop)
        self.pc_cancel = QToolButton(icon=theme.icon("close"), text="Cancel")
        self.pc_cancel.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.pc_cancel.setToolTip("Cancel (Esc)")
        self.pc_cancel.clicked.connect(self._end_crop)
        foot = QHBoxLayout()
        foot.addWidget(self.pc_apply, 1)
        foot.addWidget(self.pc_cancel)
        lay.addLayout(foot)
        self.pc_whole = QPushButton(theme.icon("arrow-expand-all"), "Show the whole page again")
        self.pc_whole.setToolTip("Bring back what a crop hid")
        self.pc_whole.clicked.connect(lambda: self.show_whole_pages())
        lay.addWidget(self.pc_whole)
        lay.addStretch()
        self.pc_own.hide()
        self.view.canvas.crop_changed.connect(self._pc_say)
        return w

    def _crop_entries(self, m, rows=None) -> None:
        """The entries of a right-click menu (the page's own, and its small picture's)."""
        if not self.session or self._crop_going:
            return
        m.addAction(theme.icon("crop"), "Crop page…" if not rows or len(rows) == 1 else f"Crop {len(rows)} pages…",
                    lambda: self.start_page_crop(rows))
        at = rows or [self.view.pno]
        if any(pc.is_cropped(self.session.doc, p) for p in at[:200] if 0 <= p < self.session.doc.page_count):
            m.addAction(theme.icon("arrow-expand-all"), "Show the whole page again", lambda: self.show_whole_pages(rows))

    # ------------------------------------------------------------- start and end
    def start_page_crop(self, rows=None) -> None:
        if not self.session or self._scan_busy or self._crop_going or getattr(self, "_table_busy", False):
            return
        rows = sorted(rows or [self.view.pno])
        if self.organising:
            self.set_organise(False, page=rows[0])
        if self._pending():
            self._apply_text()
        if self.modes.checkedId() != 0:
            self._mode(0)
        self._end_crop()
        self._select(None, apply=False)
        if self.view.pno not in rows:
            self.view.go(rows[0])
        n = self.session.doc.page_count
        self._crop_item = None
        self._cropping = True
        self._page_crop = {"rows": rows, "zoom": None, "count": n}
        self.pc_pages.setVisible(n > 1)
        self.pc_some.setVisible(1 < len(rows) < n)
        self.pc_some.setText(f"Selected pages ({len(rows)})")
        self.pc_all.setText(f"All pages ({n})")
        (self.pc_all if len(rows) == n > 1 else self.pc_some if len(rows) > 1 else self.pc_this).setChecked(True)
        self.pc_good.setChecked(False)
        self.pc_shape.blockSignals(True)
        self.pc_shape.setCurrentIndex(0)
        self.pc_shape.blockSignals(False)
        self._pc_whole_page_seen()
        r = pc.seen(self.session.doc[self.view.pno])
        (self.pc_side if r.width > r.height else self.pc_up).setChecked(True)
        self._pc_shape_changed()
        self.props.setCurrentWidget(self.pc_panel)
        self.result.msg.setStyleSheet("")
        self.result.msg.setText("Drag the corners, a side or the whole frame – then Crop page or Enter · Esc: cancel.")
        self.view.canvas.setFocusPolicy(Qt.StrongFocus)
        self.view.canvas.setFocus()

    def _pc_whole_page_seen(self) -> None:
        """The whole page fits in the window while its frame is drawn (the zoom comes back afterwards)."""
        v = self.view
        page = v.doc[v.pno].rect
        port = v.area.viewport()
        fit = min((port.width() - 2 * v.MARGIN - 8) / max(1.0, page.width),
                  (port.height() - 2 * v.MARGIN - 8) / max(1.0, page.height))
        if 0.02 < fit < v.zoom_factor():
            if self._page_crop["zoom"] is None:
                self._page_crop["zoom"] = float(v.zoom.currentData() or 0)
            v.set_zoom(round(fit, 4))

    def _end_page_crop(self) -> None:
        was, self._page_crop = self._page_crop, None
        if was and was["zoom"] is not None and self.view.doc is not None:
            self.view.set_zoom(was["zoom"])
        if was and self.props.currentWidget() is self.pc_panel:
            self.props.setCurrentIndex(0)

    def _page_crop_follow(self) -> None:
        """Another page came up while the frame is there: the frame stands on that page now."""
        self._pc_whole_page_seen()
        self._pc_place()

    # ------------------------------------------------------------- the frame
    def _pc_sizes(self) -> tuple | None:
        """(width, height) in points of the shape chosen, as the frame stands – None: free."""
        key = self.pc_shape.currentData()
        s = pc.shape(key)
        if key == pc.OWN:
            k = self.pc_unit.currentData() * pc.MM
            return self.pc_w.value() * k, self.pc_h.value() * k
        if key == "orig":
            r = pc.seen(self.session.doc[self.view.pno])
            return r.width, r.height
        if not s or not s[2]:
            return None
        a, b = s[2] * pc.MM, s[3] * pc.MM
        return (b, a) if self.pc_side.isChecked() else (a, b)

    def _pc_real_shape(self) -> bool:
        s = pc.shape(self.pc_shape.currentData())
        return bool(s and s[4])

    def _pc_shape_changed(self, *_a) -> None:
        key = self.pc_shape.currentData()
        s = pc.shape(key)
        self.pc_own.setVisible(key == pc.OWN)
        self.pc_turn.setVisible(bool(s and s[2] and s[2] != s[3]))
        self.pc_real.setVisible(self._pc_real_shape())
        self.pc_ink.setVisible(key == "free")
        self._pc_place()

    def _pc_unit_changed(self, *_a) -> None:
        k = self.pc_unit.currentData()
        for sp in (self.pc_w, self.pc_h):
            mm = sp.value() * self._pc_k
            sp.blockSignals(True)
            sp.setDecimals(1 if k == 1.0 else 2)
            sp.setValue(mm / k)
            sp.blockSignals(False)
        self._pc_k = k
        self._pc_say()

    def _pc_place(self, *_a) -> None:
        """The frame for the shape chosen, on the page that shows."""
        if self._page_crop is None or not self.session:
            return
        page = self.session.doc[self.view.pno]
        full, size = pc.seen(page), self._pc_sizes()
        own = self.pc_shape.currentData() == pc.OWN
        if size is None:
            r = fitz.Rect(full)
        elif own and size[0] <= full.width and size[1] <= full.height and min(full.width, full.height) <= 850 and \
                self._page_picture() is None:
            # (a size that fits is cut out as big as it is – not on a photo: how big such a page is says nothing)
            c = (full.tl + full.br) / 2
            r = fitz.Rect(c.x - size[0] / 2, c.y - size[1] / 2, c.x + size[0] / 2, c.y + size[1] / 2)
        else:
            r = pc.largest(full, *size)
        self._pc_frame(r, size)

    def _pc_frame(self, r: fitz.Rect, size=None) -> None:
        page = self.session.doc[self.view.pno]
        q = (r * page.derotation_matrix).normalize()
        k = None
        if size:
            k = size[1] / size[0] if page.rotation % 180 == 90 else size[0] / size[1]
        self.view.canvas.set_crop([q.tl, q.tr, q.br, q.bl], pc.whole(page), "normal", k)
        self.pc_whole.setVisible(pc.is_cropped(self.session.doc, self.view.pno))
        self._pc_say()

    def _pc_ink(self) -> None:
        if self._page_crop is None:
            return
        r = pc.ink_box(self.session.doc[self.view.pno])
        if r is None:
            self.result.msg.setText("There is no empty border to take off here.")
            return
        self._pc_frame(r)

    def _pc_say(self, *_a) -> None:
        """What the page will measure."""
        if self._page_crop is None or not self.session or self.view.canvas.crop_quad is None:
            return
        size = self._pc_sizes() if self._pc_real_shape() and self.pc_real.isChecked() else None
        if size is None:
            page = self.session.doc[self.view.pno]
            r = (self.view.canvas.crop_rect() * page.rotation_matrix).normalize()
            size = r.width, r.height
        k = self.pc_unit.currentData() if self.pc_shape.currentData() == pc.OWN else 1.0
        name = self.pc_unit.currentText() if k != 1.0 else "mm"
        w, h = size[0] / pc.MM / k, size[1] / pc.MM / k
        self.pc_size.setText(f"The page will be {w:.0f} × {h:.0f} mm" if name == "mm" else
                             f"The page will be {w:.2f} × {h:.2f} {name}")

    # ------------------------------------------------------------- doing it
    def _pc_rows(self) -> list[int]:
        if self.pc_all.isChecked():
            return list(range(self.session.doc.page_count))
        if self.pc_some.isChecked() and self.pc_some.isVisibleTo(self.pc_pages):
            return [r for r in self._page_crop["rows"] if r < self.session.doc.page_count]
        return [self.view.pno]

    def _apply_page_crop(self) -> None:
        if self._page_crop is None or not self.session or self.view.canvas.crop_quad is None:
            self._end_crop()
            return
        rows, frame = self._pc_rows(), self.view.canvas.crop_rect()
        good = self.pc_good.isChecked()
        size = self._pc_sizes() if self.pc_shape.currentData() != "orig" else None
        real = self._pc_real_shape() and self.pc_real.isChecked()
        doc = self.session.doc
        try:
            todo = pc.plan(doc, rows, self.view.pno, frame, size, real)
        except ValueError as e:
            self.result.fail(str(e))
            return
        if not good:                                       # (a frame round the whole page changes nothing)
            todo = [t for t in todo if t["paper"] or any(abs(a - b) > 0.4 for a, b in zip(t["frame"], pc.whole(doc[t["page"]]), strict=True))]
        self._end_crop()
        if not todo:
            self.result.msg.setText("The frame is the whole page – nothing to crop.")
            return
        self._pc_do(todo, good)

    def _pc_do(self, todo: list[dict], good: bool) -> None:
        n = len(todo)
        done = f"Cropped {n} pages" if n > 1 else "Page cropped"
        s, picked = self.session, [t["page"] for t in todo]
        if n <= AWAY and not good:
            self.page_change(done, lambda: s.change_pages(lambda: pc.crop_doc(s.doc, todo, good)),
                             lambda _o: self._pc_after(todo) or picked)
            return
        from . import live_doc                             # (pixels are cut, or hundreds of pages: away from the window)

        def ok(_res):
            self._crop_going = False
            self.result.clear()
            self.result.msg.setText(f"{done} – press Save to keep it.")

        def bad(msg):
            self._crop_going = False
            self.result.fail(f"Couldn't crop: {msg}")
        self._crop_going = True
        self.result.busy("Cropping…")
        live_doc.on_open(self, s, "crop_open", {"todo": todo, "for_good": good, "password": s.password}, ok, bad, self.prog,
                         lambda: self._pc_after(todo) or picked)

    def _pc_after(self, todo: list[dict]) -> None:
        """Groups made on these pages are places on the page as it was: forgotten there."""
        for t in todo:
            self.groups.pop(t["page"], None)

    def show_whole_pages(self, rows=None) -> None:
        if not self.session or self._crop_going:
            return
        rows = list(rows) if rows else self._pc_rows() if self._page_crop else [self.view.pno]
        s = self.session
        self._end_crop()
        rows = [r for r in rows if pc.is_cropped(s.doc, r)]
        if not rows:
            self.result.msg.setText("Nothing is hidden on this page.")
            return
        self.page_change("The whole page shows again" if len(rows) == 1 else f"{len(rows)} whole pages show again",
                         lambda: s.change_pages(lambda: [pc.show_whole(s.doc, r) for r in rows]),
                         lambda _o: self._pc_after([{"page": r} for r in rows]) or rows)
