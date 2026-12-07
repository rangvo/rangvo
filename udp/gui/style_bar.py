"""Phase 98 – the text panel's style buttons (the owner's point 18: "flat, borderless vector icon toggle buttons …
a 4-button mutually exclusive segmented icon bar … subtle vertical dividers").

* `StyleToggle` – a flat icon button: no border at rest, a light tint on hover, a soft fill when on. What it SHOWS
  ("on", "off" or "mixed" – some of the text) is set by the editor (`set_look`); clicking it never flips it by
  itself, the editor decides (the selected words, or the whole text). `isChecked()` stays the text box's own look
  (bold / italic of the whole box), as the tick boxes it replaces were.
* `AlignBar` – left / centre / right / justify as four such buttons, one of them on. It answers like the drop-down
  it replaces (`currentData`, `findData`, `setCurrentIndex`, `currentIndexChanged`).
* `divider()` – a thin vertical line between groups.

Colours are greys with some transparency, so they sit right on every skin, light or dark."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QStackedLayout, QToolButton, QWidget

from . import theme

CSS = """
QToolButton#styleToggle { border: none; border-radius: 5px; padding: 3px; background: transparent; }
QToolButton#styleToggle:hover { background: rgba(127, 127, 127, 40); }
QToolButton#styleToggle[look="on"] { background: rgba(127, 127, 127, 85); }
QToolButton#styleToggle[look="on"]:hover { background: rgba(127, 127, 127, 105); }
QToolButton#styleToggle[look="mixed"] { background: rgba(127, 127, 127, 38);
                                        border-bottom: 2px dotted rgba(127, 127, 127, 170);
                                        border-bottom-left-radius: 0; border-bottom-right-radius: 0; }
QToolButton#styleToggle:disabled { background: transparent; }
QFrame#styleDivider { color: rgba(127, 127, 127, 90); }
"""


class StyleToggle(QToolButton):
    def __init__(self, icon: str, tip: str, parent=None):
        super().__init__(parent, objectName="styleToggle")
        self.setIcon(theme.icon(icon))
        self.setIconSize(QSize(18, 18))
        self.setFixedSize(28, 28)
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.NoFocus)          # (the text keeps its cursor and selection)
        self.setToolTip(tip)
        self.tip = tip
        self.setStyleSheet(CSS)
        self.setProperty("look", "off")

    def nextCheckState(self):
        pass                                     # a click doesn't flip it – the editor decides what it means

    def look(self) -> str:
        return str(self.property("look") or "off")

    def set_look(self, look: str) -> None:
        """"on", "off" or "mixed" (some of the text)."""
        if self.look() != look:
            self.setProperty("look", look)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()


class AlignBar(QWidget):
    currentIndexChanged = Signal(int)
    ITEMS = (("format-align-left", "Align left", "left"), ("format-align-center", "Centre", "center"),
             ("format-align-right", "Align right", "right"), ("format-align-justify", "Justify", "justify"))

    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.buttons: list[StyleToggle] = []
        for k, (icon, tip, _v) in enumerate(self.ITEMS):
            b = StyleToggle(icon, tip)
            b.clicked.connect(lambda _c=False, k=k: self.setCurrentIndex(k))
            row.addWidget(b)
            self.buttons.append(b)
        self._i = -1
        self.setCurrentIndex(0)

    def count(self) -> int:
        return len(self.ITEMS)

    def itemData(self, i: int):
        return self.ITEMS[i][2] if 0 <= i < len(self.ITEMS) else None

    def findData(self, v) -> int:
        return next((k for k, it in enumerate(self.ITEMS) if it[2] == v), -1)

    def currentIndex(self) -> int:
        return self._i

    def currentData(self):
        return self.itemData(self._i)

    def setCurrentIndex(self, i: int) -> None:
        i = max(0, min(int(i), len(self.ITEMS) - 1))
        for k, b in enumerate(self.buttons):
            b.setChecked(k == i)
            b.set_look("on" if k == i else "off")
        if i != self._i:
            self._i = i
            if not self.signalsBlocked():
                self.currentIndexChanged.emit(i)


def divider() -> QFrame:
    f = QFrame(objectName="styleDivider")
    f.setFrameShape(QFrame.VLine)
    f.setFrameShadow(QFrame.Plain)
    f.setFixedSize(9, 20)
    f.setStyleSheet(CSS)
    return f


class NotePill(QFrame):
    """Phase 100 (the owner: the font notice under "Copy look from other text…" was cut off): a quiet pill with
    one short line – ✓ / ⚠ and the font in use – that opens to the full explanation. It grows with its text
    (never clipped) and remembers whether you keep it open. `text()` is the whole note (summary and details)."""
    toggled = Signal(bool)
    CSS = """
    QFrame#notePill { background: rgba(127, 127, 127, 22); border: 1px solid rgba(127, 127, 127, 60);
                      border-radius: 9px; }
    QFrame#notePill QLabel { background: transparent; border: none; }
    QToolButton#noteMore { border: none; padding: 0 2px; background: transparent; }
    """

    def __init__(self, parent=None):
        from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout
        super().__init__(parent, objectName="notePill")
        self.setStyleSheet(self.CSS)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.summary = QLabel("", objectName="hint", wordWrap=True)
        self.details = QLabel("", objectName="hint", wordWrap=True)
        for lab in (self.summary, self.details):
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lab.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.more = QToolButton(objectName="noteMore")
        self.more.setCheckable(True)
        self.more.setFocusPolicy(Qt.NoFocus)
        self.more.setToolTip("More about this")
        self.more.toggled.connect(self._toggled)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        top.addWidget(self.summary, 1)
        top.addWidget(self.more, 0, Qt.AlignTop)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 6, 7)
        lay.setSpacing(4)
        lay.addLayout(top)
        lay.addWidget(self.details)
        self._set_icon(False)
        self.details.hide()

    def _set_icon(self, open_: bool) -> None:
        self.more.setIcon(theme.icon("chevron-up" if open_ else "chevron-down"))

    def _toggled(self, on: bool) -> None:
        self._set_icon(on)
        self.details.setVisible(on and bool(self.details.text()))
        self.updateGeometry()
        self.toggled.emit(on)

    def set_open(self, on: bool) -> None:
        self.more.blockSignals(True)
        self.more.setChecked(on)
        self.more.blockSignals(False)
        self._set_icon(on)
        self.details.setVisible(on and bool(self.details.text()))

    def is_open(self) -> bool:
        return self.more.isChecked()

    def set_note(self, summary: str, details: str = "") -> None:
        self.summary.setText(summary)
        self.details.setText(details)
        self.more.setVisible(bool(details))
        self.details.setVisible(self.more.isChecked() and bool(details))
        self.setVisible(bool(summary))
        self.updateGeometry()

    def setText(self, text: str) -> None:            # (the QLabel it replaces: first line = the summary)
        first, _, rest = (text or "").partition("\n")
        self.set_note(first, rest)

    def text(self) -> str:
        return "\n".join(t for t in (self.summary.text(), self.details.text()) if t)


class _CurrentLayout(QStackedLayout):
    """Phase 101: a QStackedLayout that sizes itself by the page shown, not by its tallest page (Qt asks the
    layout, not the widget, so the gap under a short option came from here)."""

    def sizeHint(self):
        w = self.currentWidget()
        return w.sizeHint() if w is not None else QSize(0, 0)

    def minimumSize(self):
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else QSize(0, 0)

    def hasHeightForWidth(self) -> bool:
        w = self.currentWidget()
        return bool(w is not None and w.layout() is not None and w.layout().hasHeightForWidth())

    def heightForWidth(self, width: int) -> int:
        w = self.currentWidget()
        if w is None:
            return 0
        lay = w.layout()
        if lay is not None and lay.hasHeightForWidth():
            return max(lay.totalHeightForWidth(width), w.minimumSizeHint().height())
        return w.sizeHint().height()


class FitStack(QWidget):
    """Phase 100: a stack of pages whose height is the CURRENT page's – and follows text that wraps (Qt's
    QStackedWidget takes the tallest page and doesn't pass wrapping on, so a long note was cut off in a scroll
    area). Answers like QStackedWidget for what the editor uses."""
    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lay = _CurrentLayout(self)          # (Qt asks the layout, not the widget: it answers for the page shown)
        self._lay.currentChanged.connect(self._changed)

    def _changed(self, i: int) -> None:
        self.updateGeometry()
        self.currentChanged.emit(i)

    def addWidget(self, w) -> int:
        return self._lay.addWidget(w)

    def widget(self, i: int):
        return self._lay.widget(i)

    def count(self) -> int:
        return self._lay.count()

    def currentIndex(self) -> int:
        return self._lay.currentIndex()

    def currentWidget(self):
        return self._lay.currentWidget()

    def setCurrentIndex(self, i: int) -> None:
        self._lay.setCurrentIndex(i)
        self.updateGeometry()

    def setCurrentWidget(self, w) -> None:
        self._lay.setCurrentWidget(w)
        self.updateGeometry()

    def indexOf(self, w) -> int:
        return self._lay.indexOf(w)

    def sizeHint(self):
        w = self.currentWidget()
        return w.sizeHint() if w is not None else super().sizeHint()

    def minimumSizeHint(self):
        w = self.currentWidget()
        if w is None:
            return super().minimumSizeHint()
        m = w.minimumSizeHint()
        return QSize(m.width(), self.heightForWidth(self.width()) if self.width() > 0 else m.height())

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        w = self.currentWidget()
        if w is None:
            return 0
        lay = w.layout()
        if lay is not None and lay.hasHeightForWidth():
            return max(lay.heightForWidth(width), w.minimumSizeHint().height())
        return w.sizeHint().height()


class EmptyHint:
    """Phase 101: a quiet line in the middle of an empty table / list ("Select a folder and click Start …") –
    drawn on its viewport while it has no rows, gone with the first row."""

    @staticmethod
    def install(view, text: str):
        from PySide6.QtCore import QEvent, QObject
        from PySide6.QtGui import QPainter

        class _F(QObject):
            def refresh(self, *_a):
                try:
                    view.viewport().update()
                except RuntimeError:                     # (the table is already gone)
                    pass

            def eventFilter(self, obj, e):
                if e.type() == QEvent.Paint:
                    model = view.model()
                    if model is not None and model.rowCount() == 0 and getattr(view, "empty_text", ""):
                        p = QPainter(obj)
                        from PySide6.QtGui import QColor
                        p.setPen(QColor(theme.MUTED))
                        r = obj.rect().adjusted(24, 0, -24, 0)
                        p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, view.empty_text)
                        p.end()
                return False
        view.empty_text = text
        f = _F(view)
        view.viewport().installEventFilter(f)
        model = view.model()
        if model is not None:
            for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset):
                sig.connect(f.refresh)                   # (disconnected by Qt when the table goes)
        view._empty_filter = f
        return f
