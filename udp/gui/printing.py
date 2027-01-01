"""Printing PDFs and eBooks (Phase 32) – used by PDF Tools (Ctrl+P, the printer button on every page view) and
the Reader.

Ctrl+P opens a print preview (Qt's QPrintPreviewDialog) with the app's own extras in its toolbar: **Scaling**
(fit to paper · actual size · shrink only if too big) and **Colour** (colour · black & white, to save ink). The
preview already has portrait / landscape, page setup (paper size, margins) and zoom; its Print button opens the
normal Windows print dialog (printer, its properties, copies, **page range** "All / Current page / Pages 2-5").
Pages are turned the right way automatically ("auto-rotate": a landscape page on portrait paper is turned).
A very long document (more than PREVIEW_MAX pages) goes straight to the Windows print dialog with a small options
box, because a preview of hundreds of pages would take long to draw.

A PDF whose owner forbade printing (Password protect → "stop printing") is not printed – the app says so; open it
with its owner password (Password protect → Unlock) if it is yours.

Each page is drawn by PyMuPDF at the size it has on the paper (at most 300 dpi there; print_render.py) and handed to
the printer as a picture.

Phase 131 – the window stays live: pages are drawn by the helper process, the printer is fed by a thread of its own
(print_job.py, qt_release.py), a printer that only prints black is sent grey pictures, and the preview of heavy pages
shows its progress.

Phase 60 – exactly which pages: the preview's own bar has **Pages** (all · the current page · odd · even · a list
like "1-3, 7, 10-"), **Reverse order** and **Pages per sheet** (1 · 2 · 4). The preview shows exactly the sheets that
will come out; with "All pages" the Windows print window's own page range still works as before.

Phase 65 – **Booklet**: in Pages per sheet. Two pages on each side of a landscape sheet, in the order that reads
right when the stack is folded in the middle (blank pages make the count a multiple of 4). **Sides**: both (a printer
that prints on both sides – flip on the short edge; the app asks Windows for that), or the front sides only, then
the back sides only (turn the stack over in between – for printers that print on one side). Reverse order turns the
order of the sheets round.
"""
from __future__ import annotations

import re

import pymupdf as fitz
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPageLayout, QPaintEngine, QPainter
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QMessageBox, QProgressDialog, QToolBar, QWidget)
from PySide6.QtPrintSupport import QPrintDialog, QPrinter, QPrinterInfo, QPrintPreviewDialog, QPrintPreviewWidget

from . import print_job

PREVIEW_MAX = 150                  # longer documents skip the preview
MAX_DPI = 300
PREVIEW_DPI = 110
MANY_PREVIEW = 40                  # (a preview of more pages than this is drawn at PREVIEW_DPI_MANY: less memory)
PREVIEW_DPI_MANY = 80
SCALINGS = [("Fit to paper", "fit"), ("Actual size", "actual"), ("Shrink only if too big", "shrink")]
COLOURS = [("Colour", "colour"), ("Black & white (saves ink)", "gray")]
PAGE_CHOICES = [("All pages", "all"), ("Current page", "current"), ("Odd pages (1, 3, 5 …)", "odd"),
                ("Even pages (2, 4, 6 …)", "even"), ("These pages:", "custom")]
PER_SHEET = [("1 page per sheet", 1), ("2 pages per sheet", 2), ("4 pages per sheet", 4),
             ("Booklet (fold in the middle)", "booklet")]
BOOKLET_SIDES = [("Both sides (two-sided printer)", "both"), ("Front sides only (1st run)", "front"),
                 ("Back sides only (2nd run, stack turned over)", "back")]


def sheet_plan(pages: list[int], per_sheet, side: str = "both", reverse: bool = False) -> list[list[int | None]]:
    """What goes on each printed side, in order: lists of page numbers (None = left blank).
    `pages` are already in printing order for 1 / 2 / 4 per sheet; for a booklet they are in reading order and
    `reverse` turns the sheets round."""
    if per_sheet == "booklet":
        from ..pdf_tools import booklet_sides
        sides = booklet_sides(pages)
        if side == "front":
            sides = sides[0::2]
        elif side == "back":
            sides = sides[1::2]
        if reverse:
            if side == "both":                                   # (whole sheets: front and back stay together)
                pairs = [sides[i:i + 2] for i in range(0, len(sides), 2)]
                sides = [x for pair in reversed(pairs) for x in pair]
            else:
                sides = list(reversed(sides))
        return sides
    n = per_sheet if per_sheet in (1, 2, 4) else 1
    return [pages[i:i + n] for i in range(0, len(pages), n)]


def chosen_pages(choice: str, count: int, current: int = 0, custom: str = "", reverse: bool = False) -> list[int]:
    """The pages to print (0-based, in printing order) for a choice of PAGE_CHOICES; [] when "These pages" is empty
    or wrong."""
    if choice == "current":
        out = [max(0, min(count - 1, current))]
    elif choice == "odd":
        out = list(range(0, count, 2))
    elif choice == "even":
        out = list(range(1, count, 2))
    elif choice == "custom":
        out = parse_ranges(custom, count)
    else:
        out = list(range(count))
    return list(reversed(out)) if reverse else out


def cells(area: QRectF, n: int) -> list[QRectF]:
    """Where the pages go on one sheet: 1 · 2 (side by side on a wide sheet, one above the other on a tall one) ·
    4 (2 × 2), with a small gap."""
    if n <= 1:
        return [QRectF(area)]
    gap = min(area.width(), area.height()) * 0.02
    if n == 2:
        if area.width() >= area.height():
            w = (area.width() - gap) / 2
            return [QRectF(area.x(), area.y(), w, area.height()), QRectF(area.x() + w + gap, area.y(), w,
                                                                          area.height())]
        h = (area.height() - gap) / 2
        return [QRectF(area.x(), area.y(), area.width(), h), QRectF(area.x(), area.y() + h + gap, area.width(), h)]
    w, h = (area.width() - gap) / 2, (area.height() - gap) / 2
    return [QRectF(area.x() + i * (w + gap), area.y() + j * (h + gap), w, h) for j in (0, 1) for i in (0, 1)]


def can_print(doc: fitz.Document) -> bool:
    """False when the PDF's owner forbade printing (and it wasn't opened with the owner password)."""
    try:
        return not doc.is_pdf or bool(doc.permissions & fitz.PDF_PERM_PRINT)
    except Exception:  # noqa: BLE001
        return True


def parse_ranges(text: str, count: int) -> list[int]:
    """"1-3, 7, 10-" → 0-based page numbers (in order, no repeats); [] if the text is empty or wrong."""
    out: list[int] = []
    for part in re.split(r"[,;]\s*", (text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d*)\s*[-–]\s*(\d*)|(\d+)", part.strip())
        if not m:
            return []
        if m.group(3):
            a = b = int(m.group(3))
        else:
            a = int(m.group(1) or 1)
            b = int(m.group(2) or count)
        for p in range(max(1, a), min(count, b) + 1):
            if p - 1 not in out:
                out.append(p - 1)
    return out


def pages_to_print(printer: QPrinter, count: int, current: int) -> list[int]:
    rng = printer.printRange()
    if rng == QPrinter.CurrentPage:
        return [max(0, min(count - 1, current))]
    if rng == QPrinter.PageRange:
        ranges = printer.pageRanges()
        if not ranges.isEmpty():
            out = []
            for r in ranges.toRangeList():
                out += [p - 1 for p in range(r.from_, r.to + 1) if 1 <= p <= count and p - 1 not in out]
            return out
        a, b = printer.fromPage(), printer.toPage()
        if a and b:
            return [p - 1 for p in range(a, b + 1) if 1 <= p <= count]
    return list(range(count))


def layout(printer: QPrinter, pages: list[int], scaling: str = "fit", colour: str = "colour",
           dpi: int | None = None, per_sheet=1, side: str = "both", reverse: bool = False):
    """(items, sheet_of, sides, how): items [index, page, x, y, w, h of its place] in printing order, sheet_of[index] =
    the printed side it is on, the number of sides, and print_render.tiles()'s other arguments."""
    plan = sheet_plan(pages, per_sheet, side, reverse)
    per_sheet = 2 if per_sheet == "booklet" else (per_sheet if per_sheet in (1, 2, 4) else 1)
    res = printer.resolution()
    dpi = dpi or min(MAX_DPI, res)
    paint = printer.pageLayout().paintRectPixels(res)
    sheet = QRectF(0, 0, paint.width(), paint.height())
    slots = cells(sheet, per_sheet)
    items, sheet_of = [], []
    for si, sd in enumerate(plan):
        for k, pno in enumerate(sd):
            if pno is None:
                continue
            a = slots[k]
            items.append([len(items), pno, a.x(), a.y(), a.width(), a.height()])
            sheet_of.append(si)
    how = {"sheet": (sheet.width(), sheet.height()), "res": res, "scaling": scaling, "per_sheet": per_sheet,
           "out_scale": min(1.0, dpi / res), "gray": colour == "gray"}
    return items, sheet_of, len(plan), how


def black_only(printer: QPrinter) -> bool:
    """A printer that prints black only, or set to black & white: grey pictures are enough (a third of the data)."""
    if printer.outputFormat() == QPrinter.PdfFormat:
        return False
    try:
        if printer.colorMode() == QPrinter.GrayScale:
            return True
        return list(QPrinterInfo(printer).supportedColorModes()) == [QPrinter.GrayScale]
    except Exception:  # noqa: BLE001 – (a driver that doesn't say)
        return False


def render(printer: QPrinter, doc: fitz.Document, pages: list[int], scaling: str = "fit", colour: str = "colour",
           dpi: int | None = None, progress=None, per_sheet=1, side: str = "both", reverse: bool = False,
           feed=None) -> int:
    """Draw the pages onto a preview or a PDF file, here and now – `per_sheet` (1, 2, 4 or "booklet") pages on each
    sheet. A real printer goes through print_job.send. `feed`: pictures drawn before (print_job.Ready).
    Returns how many pages were printed (fewer if cancelled)."""
    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError("the printer couldn't be started")
    done = 0
    try:
        items, sheet_of, sides, how = layout(printer, pages, scaling, colour, dpi, per_sheet, side, reverse)
        source = feed if feed is not None else print_job.Local(doc, items, how)
        cur = 0
        while True:
            got = source.next()
            if got is print_job.END:
                while cur < sides - 1:                     # trailing blank sides (a booklet's last back)
                    printer.newPage()
                    cur += 1
                break
            index, first, x, y, w, h, img = got
            if first and progress is not None and not progress(done, len(items)):
                break
            while cur < sheet_of[index]:                   # (a side that is all blank is still a sheet side)
                printer.newPage()
                cur += 1
            painter.drawImage(QRectF(x, y, w, h), img)
            done += 1 if first else 0
    finally:
        painter.end()
    return done


def _page_widgets(count: int):
    """The Pages choice, its "These pages" box, Reverse order and Pages per sheet (Phase 60)."""
    from PySide6.QtWidgets import QCheckBox, QLineEdit
    pages = QComboBox()
    for label, v in PAGE_CHOICES:
        pages.addItem(label, v)
    custom = QLineEdit(placeholderText=f"e.g. 1-3, 7, 10-  (1 – {count})")
    custom.setEnabled(False)
    custom.setMinimumWidth(130)
    custom.setToolTip("Pages (e.g. 1-3, 7, 10-)")
    pages.currentIndexChanged.connect(lambda _i: (custom.setEnabled(pages.currentData() == "custom"),
                                                  custom.setFocus() if pages.currentData() == "custom" else None))
    reverse = QCheckBox("Reverse order (last page first)")
    per_sheet = QComboBox()
    for label, v in PER_SHEET:
        per_sheet.addItem(label, v)
    sides = QComboBox()
    for label, v in BOOKLET_SIDES:
        sides.addItem(label, v)
    sides.setToolTip("Two-sided by hand")
    sides.setVisible(False)
    per_sheet.currentIndexChanged.connect(lambda _i: sides.setVisible(per_sheet.currentData() == "booklet"))
    per_sheet.sides_box = sides
    return pages, custom, reverse, per_sheet


class _Options(QDialog):
    """The small options box shown before the Windows print dialog for very long documents."""

    def __init__(self, parent, count: int):
        super().__init__(parent)
        self.setWindowTitle("Print")
        self.scaling, self.colour = QComboBox(), QComboBox()
        for label, v in SCALINGS:
            self.scaling.addItem(label, v)
        for label, v in COLOURS:
            self.colour.addItem(label, v)
        self.pages, self.custom, self.reverse, self.per_sheet = _page_widgets(count)
        f = QFormLayout(self)
        f.addRow(QLabel(f"{count} pages – too many for a quick preview. Choose the pages here (or All pages, and "
                        "choose them in the next window), then the printer.", wordWrap=True))
        row = QHBoxLayout()
        row.addWidget(self.pages)
        row.addWidget(self.custom, 1)
        f.addRow("Pages", row)
        f.addRow("", self.reverse)
        f.addRow("Per sheet", self.per_sheet)
        self.sides = self.per_sheet.sides_box
        f.addRow("", self.sides)
        f.addRow("Scaling", self.scaling)
        f.addRow("Colour", self.colour)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)


def print_document(parent, doc: fitz.Document | None, current: int = 0, title: str = "",
                   printer: QPrinter | None = None) -> int:
    """Ctrl+P. Returns the number of pages sent to the printer (0 if nothing was printed)."""
    if doc is None or doc.page_count == 0:
        QMessageBox.information(parent, "Print", "Open a PDF first.")
        return 0
    if not can_print(doc):
        QMessageBox.warning(parent, "Print", "The owner of this PDF doesn't allow printing it.\n\nIf it is yours, "
                                             "unlock it with its owner password (PDF Tools → Password protect → "
                                             "Unlock) and print the unlocked copy.")
        return 0
    # (an eBook is printed with the pages as laid out in the Reader – its text size and page size)
    printer = printer or QPrinter(QPrinter.HighResolution)
    printer.setDocName(title or "Document")
    printer.setFromTo(1, doc.page_count)
    first = doc[0].rect
    printer.setPageOrientation(QPageLayout.Landscape if first.width > first.height else QPageLayout.Portrait)
    state = {"scaling": "fit", "colour": "colour", "printed": 0, "pages": "all", "custom": "", "reverse": False,
             "per_sheet": 1, "side": "both"}

    def flip(pages: list[int]) -> list[int]:
        """Reverse order: the pages for 1 / 2 / 4 per sheet; a booklet turns its sheets round (in render)."""
        return list(reversed(pages)) if state["reverse"] and state["per_sheet"] != "booklet" else pages

    def chosen(p: QPrinter | None) -> list[int]:
        """The pages that come out: this bar's choice – or, with "All pages", the print window's range."""
        if state["pages"] == "all" and p is not None:
            return flip(pages_to_print(p, doc.page_count, current))
        return flip(chosen_pages(state["pages"], doc.page_count, current, state["custom"]))

    def extra():
        return {"per_sheet": state["per_sheet"], "side": state["side"],
                "reverse": state["reverse"] and state["per_sheet"] == "booklet"}

    def to_printer(p: QPrinter):
        if p.paintEngine() is not None and p.paintEngine().type() == QPaintEngine.Picture:
            pages = flip(chosen_pages(state["pages"], doc.page_count, current, state["custom"]))
            dpi = PREVIEW_DPI if len(pages) <= MANY_PREVIEW else PREVIEW_DPI_MANY
            how = (state["scaling"], state["colour"], dpi)
            items, _on, _sides, tiles_how = layout(p, pages, *how, **extra())
            ready = print_job.prepare(parent, doc, items, tiles_how)      # (before the preview's painter starts)
            render(p, doc, pages, *how, feed=ready, **extra())
            return                                       # (the preview: exactly what will be printed, quickly)
        if state["per_sheet"] == "booklet":
            booklet_printer(p, state["side"])
        pages = chosen(p)
        if not pages:
            QMessageBox.warning(parent, "Print", "Which pages? Type page numbers like 1-3, 7 – or choose All pages.")
            return
        colour = "gray" if black_only(p) else state["colour"]
        if p.outputFormat() != QPrinter.PdfFormat:       # (a printer: the window stays live – Phase 131)
            items, sheet_of, sides, how = layout(p, pages, state["scaling"], colour, **extra())
            state["printed"] = print_job.send(parent, p, doc, items, how, sides, sheet_of)
            return
        prog = QProgressDialog("Printing…", "Stop", 0, len(pages), parent)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(400)

        def step(n, _total):
            prog.setValue(n)
            QApplication.processEvents()
            return not prog.wasCanceled()
        state["printed"] = render(p, doc, pages, state["scaling"], colour, progress=step, **extra())
        prog.setValue(len(pages))

    if doc.page_count > PREVIEW_MAX:
        opts = _Options(parent, doc.page_count)
        if opts.exec() != QDialog.Accepted:
            return 0
        state["scaling"], state["colour"] = opts.scaling.currentData(), opts.colour.currentData()
        state.update(pages=opts.pages.currentData(), custom=opts.custom.text(), reverse=opts.reverse.isChecked(),
                     per_sheet=opts.per_sheet.currentData(), side=opts.sides.currentData())
        if state["per_sheet"] == "booklet":
            booklet_printer(printer, state["side"])
        dlg = QPrintDialog(printer, parent)
        dlg.setOptions(dlg.options() | QPrintDialog.PrintPageRange | QPrintDialog.PrintCurrentPage)
        if dlg.exec() != QDialog.Accepted:
            return 0
        to_printer(printer)
        return state["printed"]

    preview = make_preview(parent, printer, title, state, to_printer, doc.page_count, current)
    preview.exec()
    return state["printed"]


def booklet_printer(p: QPrinter, side: str) -> None:
    """A booklet is printed on landscape paper; both sides at once = two-sided, flipped on the short edge."""
    p.setPageOrientation(QPageLayout.Landscape)
    if side == "both":
        p.setDuplex(QPrinter.DuplexShortSide)


def booklet_hint(count: int, side: str) -> str:
    from ..pdf_tools import booklet_sides
    sheets = len(booklet_sides(list(range(count)))) // 2 if count else 0
    how = {"both": "two-sided, flip on the short edge", "front": "now the fronts – then turn the stack over",
           "back": "the backs – the printed stack turned over"}[side]
    return f"{count} page{'s' if count != 1 else ''} → a booklet of {sheets} sheet{'s' if sheets != 1 else ''} ({how}); fold in the middle"


def make_preview(parent, printer: QPrinter, title: str, state: dict, paint, count: int = 0,
                 current: int = 0) -> QPrintPreviewDialog:
    """The print preview with the app's extras (Scaling, Colour) added to its own toolbar. Its Print button opens
    the Windows print dialog (printer, copies, page range); then `paint` is called for the real printer."""
    preview = QPrintPreviewDialog(printer, parent)
    preview._printer = printer                      # (Qt doesn't own the printer: keep it alive with the dialog)
    preview.setWindowTitle(f"Print – {title}" if title else "Print")
    preview.resize(1000, 760)
    preview.paintRequested.connect(paint)
    widget = preview.findChild(QPrintPreviewWidget)
    bar = preview.findChild(QToolBar)
    scaling, colour = QComboBox(), QComboBox()
    for label, v in SCALINGS:
        scaling.addItem(label, v)
    for label, v in COLOURS:
        colour.addItem(label, v)
    scaling.setToolTip("Scaling")
    colour.setToolTip("Colour or black & white")

    pages, custom, reverse, per_sheet = _page_widgets(max(1, count))
    info = QLabel("")
    info.setObjectName("hint")

    sides = per_sheet.sides_box

    def changed(_i=0):
        state["scaling"], state["colour"] = scaling.currentData(), colour.currentData()
        was_booklet = state.get("per_sheet") == "booklet"
        state.update(pages=pages.currentData(), custom=custom.text(), reverse=reverse.isChecked(),
                     per_sheet=per_sheet.currentData(), side=sides.currentData())
        booklet = state["per_sheet"] == "booklet"
        if booklet:
            booklet_printer(printer, state["side"])
        elif was_booklet:
            printer.setDuplex(QPrinter.DuplexAuto)
        if count:
            chosen = chosen_pages(state["pages"], count, current, state["custom"], state["reverse"])
            bad = state["pages"] == "custom" and not chosen
            custom.setStyleSheet("border: 1px solid #e05555;" if bad and custom.text().strip() else "")
            sheets = -(-len(chosen) // (2 if booklet else state["per_sheet"])) if chosen else 0
            info.setText("Type the pages, e.g. 1-3, 7" if bad else booklet_hint(len(chosen), state["side"])
                         if booklet else
                         f"{len(chosen)} page{'s' if len(chosen) != 1 else ''} on {sheets} sheet"
                         f"{'s' if sheets != 1 else ''}" + (" – or choose pages in the printer window"
                                                            if state["pages"] == "all" else ""))
        if widget is not None:
            if booklet:
                widget.setLandscapeOrientation()
            widget.updatePreview()
    for box in (scaling, colour, pages, per_sheet, sides):
        box.currentIndexChanged.connect(changed)
    reverse.toggled.connect(changed)
    custom.editingFinished.connect(changed)
    custom.textChanged.connect(lambda _t: (changed() if parse_ranges(custom.text(), max(1, count)) or
                                           not custom.text().strip() else None))
    row = QWidget()                                 # a bar under the preview's own toolbar
    rl = QHBoxLayout(row)
    rl.setContentsMargins(8, 4, 8, 4)
    rl.addWidget(QLabel("Pages"))
    rl.addWidget(pages)
    rl.addWidget(custom)
    rl.addWidget(reverse)
    rl.addWidget(per_sheet)
    rl.addWidget(sides)
    for label, box in (("Scaling", scaling), ("Colour", colour)):
        rl.addWidget(QLabel(label))
        rl.addWidget(box)
    rl.addWidget(info, 1)
    if preview.layout() is not None:
        preview.layout().insertWidget(1 if bar is not None else 0, row)
    elif bar is not None:
        bar.addSeparator()
        bar.addWidget(row)
    preview.scaling_box, preview.colour_box, preview.preview_widget = scaling, colour, widget   # (for the tests)
    preview.pages_box, preview.custom_box, preview.reverse_box, preview.per_sheet_box = pages, custom, reverse, \
        per_sheet
    preview.info_label = info
    preview.sides_box = sides
    changed()
    return preview
