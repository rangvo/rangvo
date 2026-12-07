"""The typing box of PDF Tools → Edit (Phase 104: moved out of pdf_page.py, which had grown past 7,600 lines – the
first part of splitting it bit by bit; pdf_page still offers it under the same name).

Typing right on the page, in the PDF's font, size and colour; a click first only selects the box (Delete, the arrow
keys and Ctrl+D act on the box), typing, F2 or a click into the text edits its words (Phase 68); Ctrl+B / I / U /
Shift+X style the selected words (Phase 97–98); raised letters shown raised (Phase 103)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QFrame, QPlainTextEdit

DRAG_START = 4                        # pixels the pointer moves before a drag starts (= PdfCanvas.DRAG_START)


class InlineEditor(QPlainTextEdit):
    """Typing right on the page, in the PDF's font, size and colour (what you see is what you get).

    Phase 68: a text you click is first only *selected* (the box – no blinking cursor): Delete removes the whole
    box, the arrow keys move it (Shift: 10 points), Ctrl+D copies it. Typing a letter, F2, or clicking into the
    text starts editing the words (then Delete deletes letters again, as usual)."""
    commit = Signal()
    cancel = Signal()
    delete_box = Signal()
    nudge = Signal(float, float)
    duplicate = Signal()
    mode_changed = Signal(bool)
    type_hint = Signal()                  # Phase 97: a letter pressed while the box is only selected
    styled = Signal()                     # Phase 97: a word or a letter made bold / italic / underlined
    style_key = Signal(str)               # Phase 98: Ctrl+B / I / U / Shift+X pressed – "b", "i", "u" or "s"
    drag_out = Signal(object)             # Phase 97: a selected box dragged – QPointF where it was grabbed (canvas)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.single = True
        self.box_mode = False
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self.setContentsMargins(0, 0, 0, 0)
        self.setViewportMargins(0, 0, 0, 0)
        self.setToolTip("")
        self.hide()

    def set_box_mode(self, on: bool):
        if self.box_mode == on:
            return
        self.box_mode = on
        self.setCursorWidth(0 if on else 1)
        self.viewport().setCursor(Qt.SizeAllCursor if on else Qt.IBeamCursor)
        self.mode_changed.emit(on)

    def event(self, e):
        # the box's own keys win over the app's shortcuts (Ctrl+V pastes links elsewhere in the app)
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.ShortcutOverride and self._style_of(e):
            e.accept()                               # (Phase 97: bold / italic / underline – also when selected)
            return True
        if e.type() == QEvent.ShortcutOverride and self.box_mode and \
                (e.key() in (Qt.Key_Delete, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down) or
                 (e.key() == Qt.Key_D and e.modifiers() & Qt.ControlModifier)):
            e.accept()
            return True
        return super().event(e)

    _press = None
    base_bold = False                     # the box's own look (what a letter without a mark of its own has)
    base_italic = False

    KEYS = "bius"                         # (the order of run_style's answer)

    def run_style(self, fmt) -> tuple[bool, bool, bool, bool]:
        """(bold, italic, underline, strikethrough) of a letter – a letter without a mark of its own has the box's."""
        from PySide6.QtGui import QTextFormat
        b = fmt.fontWeight() >= 600 if fmt.hasProperty(QTextFormat.FontWeight) else self.base_bold
        i = fmt.fontItalic() if fmt.hasProperty(QTextFormat.FontItalic) else self.base_italic
        return bool(b), bool(i), bool(fmt.fontUnderline()), bool(fmt.fontStrikeOut())

    def styles_in(self, whole: bool = False) -> dict:
        """Phase 98: {"b": True / False / None (mixed), …} over the selected letters – or the whole text, or (no
        selection while typing) what is typed next."""
        cur = self.textCursor()
        if not whole and not cur.hasSelection():
            return dict(zip(self.KEYS, self.run_style(cur.charFormat())))
        lo, hi = (0, self.document().characterCount() - 1) if whole else (cur.selectionStart(), cur.selectionEnd())
        seen: list = []
        blk = self.document().begin()
        while blk.isValid():
            it = blk.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid() and frag.position() < hi and frag.position() + frag.length() > lo and \
                        frag.text().strip():
                    seen.append(self.run_style(frag.charFormat()))
                it += 1
            blk = blk.next()
        if not seen:
            seen = [self.run_style(self.currentCharFormat())]
        out = {}
        for k, key in enumerate(self.KEYS):
            vals = {st[k] for st in seen}
            out[key] = vals.pop() if len(vals) == 1 else None
        return out

    def toggle_style(self, which: str, whole: bool = False, on: bool | None = None) -> None:
        """Phase 97 (the owner: "I am unable to bold italics or underline any word or letter"): bold / italic /
        underline – Phase 98 also strikethrough – on the selected letters (or on what is typed next); `whole`: on
        all of the text. `on` None: on unless all of it already is (as in Word)."""
        from PySide6.QtGui import QTextCharFormat
        if on is None:
            on = self.styles_in(whole)[which] is not True
        f = QTextCharFormat()
        if which == "b":
            f.setFontWeight(700 if on else 400)
        elif which == "i":
            f.setFontItalic(on)
        elif which == "u":
            f.setFontUnderline(on)
            if on:
                f.setFontStrikeOut(False)            # (one line per letter – the PDF's layout draws only one)
        else:
            f.setFontStrikeOut(on)
            if on:
                f.setFontUnderline(False)
        cur = self.textCursor()
        if whole:
            cur = QTextCursor(self.document())
            cur.select(QTextCursor.Document)
            cur.mergeCharFormat(f)
            self.mergeCurrentCharFormat(f)           # (and what is typed next)
        elif cur.hasSelection():
            cur.mergeCharFormat(f)
        else:
            self.mergeCurrentCharFormat(f)
        self.styled.emit()

    def _fmt_at(self, pos: int):
        from PySide6.QtGui import QTextCursor
        c = QTextCursor(self.document())
        c.setPosition(max(0, min(pos, self.document().characterCount() - 1)))
        return c.charFormat()

    def raise_letters(self, marks) -> None:
        """Phase 100's finding, done in Phase 103: the letters the PDF has raised or lowered (1st, H₂O) shown so in
        the typing box too (marks: "sup" / "sub" / "" per letter). Only the look – the page keeps them as the
        PDF had them (Phase 100); a letter typed next to them is written plain."""
        if not marks:
            return
        from PySide6.QtGui import QTextCharFormat, QTextCursor
        doc = self.document()
        for i, m in enumerate(marks[:max(0, doc.characterCount() - 1)]):
            if m not in ("sup", "sub"):
                continue
            cur = QTextCursor(doc)
            cur.setPosition(i)
            cur.setPosition(i + 1, QTextCursor.KeepAnchor)
            f = QTextCharFormat()
            f.setVerticalAlignment(QTextCharFormat.AlignSuperScript if m == "sup" else QTextCharFormat.AlignSubScript)
            cur.mergeCharFormat(f)
        end = self.textCursor()
        end.movePosition(QTextCursor.End)
        plain = QTextCharFormat()
        plain.setVerticalAlignment(QTextCharFormat.AlignNormal)
        end.setCharFormat(plain)
        self.setTextCursor(end)

    def runs(self) -> list:
        """The text as runs of (text, bold, italic, underline, strikethrough)."""
        out: list = []
        blk = self.document().begin()
        first = True
        while blk.isValid():
            if not first:
                out.append(["\n", self.base_bold, self.base_italic, False, False])
            first = False
            it = blk.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    st = self.run_style(frag.charFormat())
                    if out and tuple(out[-1][1:]) == st and out[-1][0] != "\n":
                        out[-1][0] += frag.text()
                    else:
                        out.append([frag.text(), *st])
                it += 1
            blk = blk.next()
        return [tuple(r) for r in out]

    @staticmethod
    def _style_of(e) -> str:
        """Ctrl+B / I / U, Ctrl+Shift+X → "b" / "i" / "u" / "s" ("" for any other key)."""
        mods = e.modifiers()
        if not mods & Qt.ControlModifier or mods & Qt.AltModifier:
            return ""
        if mods & Qt.ShiftModifier:
            return "s" if e.key() == Qt.Key_X else ""
        return {Qt.Key_B: "b", Qt.Key_I: "i", Qt.Key_U: "u"}.get(e.key(), "")

    def mousePressEvent(self, e):
        if self.box_mode and e.button() == Qt.LeftButton:
            self._press = e.position()               # Phase 97: selected – a drag moves the box, a click types
            e.accept()
            return
        self.set_box_mode(False)                     # a click into the text: editing the words
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.box_mode and self._press is not None and e.buttons() & Qt.LeftButton:
            if (e.position() - self._press).manhattanLength() >= DRAG_START:
                at = self.mapToParent(self._press.toPoint())
                self._press = None
                self.drag_out.emit(QPointF(at))
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.box_mode and self._press is not None:
            self._press = None                       # a click without a drag: typing, where it was clicked
            self.set_box_mode(False)
            self.setTextCursor(self.cursorForPosition(e.position().toPoint()))
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.set_box_mode(False)                     # Phase 97: a double-click on a text box – typing in it
        super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers()
        if k == Qt.Key_Escape:
            self.cancel.emit()
            return
        style = self._style_of(e)
        if style:
            self.style_key.emit(style)               # (Phase 98: the panel decides – the words or the whole text)
            return
        if self.box_mode and k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_F2) and not mods & Qt.ControlModifier:
            self.set_box_mode(False)                 # Phase 97: Enter on a selected text box – typing starts
            self.moveCursor(QTextCursor.End)
            return
        if k in (Qt.Key_Return, Qt.Key_Enter) and (mods & Qt.ControlModifier or
                                                   (self.single and not mods & Qt.ShiftModifier)):
            self.commit.emit()
            return
        if self.box_mode:
            if k == Qt.Key_Delete:
                self.delete_box.emit()
                return
            arrows = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
            if k in arrows:
                step = 10.0 if mods & Qt.ShiftModifier else 1.0
                self.nudge.emit(arrows[k][0] * step, arrows[k][1] * step)
                return
            if k == Qt.Key_D and mods & Qt.ControlModifier:
                self.duplicate.emit()
                return
            if k in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_Tab):
                return
            if mods & (Qt.ControlModifier | Qt.AltModifier):
                super().keyPressEvent(e)             # (Ctrl+C and the other shortcuts still work)
                return
            # Phase 97 (the owner's specification: "Do not focus the text cursor or allow typing on the first
            # click"): a selected box doesn't take letters – a double-click, a second click or Enter types
            self.type_hint.emit()
            return
        super().keyPressEvent(e)
