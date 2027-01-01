"""Spelling as you type (Phase 91): misspelt words get a red wavy line, a real word that is wrong in its sentence
("to by a book") a blue one; right-click one for what you meant, Add to dictionary or Ignore. Used by the PDF
tool's text editing (on the page and in the panel), the notes, comments and form fields. The checking itself is
`udp.spelling` (made in the background the first time – the editor never waits for it)."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QColor, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QMenu, QPlainTextEdit, QTextEdit,
                               QVBoxLayout)

from .. import config
from .. import spelling

RED = QColor("#e5484d")
BLUE = QColor("#3e8ef7")
LONG_TEXT = 200_000          # (a very long text – a whole book pasted in – isn't checked: it would only slow typing)


def enabled() -> bool:
    try:
        return bool(config.load().spell_check)
    except Exception:  # noqa: BLE001
        return True


class SpellHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)
        self._waiting = False
        self.base: list = []                                   # (31 Dec 2026: the look the letters have anyway – [(from, how many, format)] in
        #                                                        the whole text. A checker replaces every format it doesn't set itself:
        #                                                        the letters of a scan's line lost their size and width with it)
        self.wrong = QTextCharFormat()
        self.wrong.setUnderlineStyle(QTextCharFormat.SpellCheckUnderline)
        self.wrong.setUnderlineColor(RED)
        self.sentence = QTextCharFormat()
        self.sentence.setUnderlineStyle(QTextCharFormat.SpellCheckUnderline)
        self.sentence.setUnderlineColor(BLUE)

    def highlightBlock(self, text: str):
        at, n = self.currentBlock().position(), len(text)
        for a, k, fmt in self.base:
            x0, x1 = max(a - at, 0), min(a + k - at, n)
            if x1 > x0:
                self.setFormat(x0, x1 - x0, fmt)
        if not text or not enabled() or self.document().characterCount() > LONG_TEXT:
            return
        sp = spelling.get(wait=False)
        if sp is None:                                         # (still being made: look again when it is)
            if not self._waiting:
                self._waiting = True
                QTimer.singleShot(300, self._again)
            return
        for a, b, _w, kind in sp.check(text):
            mark = self.wrong if kind == "spelling" else self.sentence
            if not self.base:
                self.setFormat(a, b - a, mark)
                continue
            for i in range(a, b):
                f = QTextCharFormat(self.format(i))
                f.merge(mark)
                self.setFormat(i, 1, f)

    def _again(self):
        self._waiting = False
        if spelling.get(wait=False) is None:
            self._waiting = True
            QTimer.singleShot(300, self._again)
        else:
            self.rehighlight()


class _Menu(QObject):
    """The right-click menu of a checked editor: what you meant first, then the editor's own menu."""

    def __init__(self, edit):
        super().__init__(edit)
        self.edit = edit
        edit.setContextMenuPolicy(Qt.CustomContextMenu)
        edit.customContextMenuRequested.connect(self.show)

    def word_at(self, pos):
        """(cursor over the word, the word, its paragraph's text, start, end) – or None."""
        cur = self.edit.cursorForPosition(pos)
        block = cur.block()
        text = block.text()
        at = cur.position() - block.position()
        for m in spelling.WORD_RE.finditer(text):
            if m.start() <= at <= m.end():
                c = QTextCursor(block)
                c.setPosition(block.position() + m.start())
                c.setPosition(block.position() + m.end(), QTextCursor.KeepAnchor)
                return c, m.group(), text, m.start(), m.end()
        return None

    def build(self, pos) -> QMenu:
        menu = self.edit.createStandardContextMenu(pos)
        first = menu.actions()[0] if menu.actions() else None
        sp = spelling.get(wait=False) if enabled() else None
        hit = self.word_at(pos) if sp else None
        added = []

        def put(action):
            menu.insertAction(first, action)
            added.append(action)

        if hit:
            cur, word, text, a, b = hit
            prev, nxt = sp.neighbours(text, a, b)
            if not sp.known(word):
                tips = sp.suggest(word, prev, nxt)
                if not tips:
                    act = menu.addAction("No suggestions")
                    act.setEnabled(False)
                    put(act)
                for t in tips:
                    act = menu.addAction(t)
                    f = act.font()
                    f.setBold(True)
                    act.setFont(f)
                    act.triggered.connect(lambda _c=False, c=cur, t=t: self.replace(c, t))
                    put(act)
                act = menu.addAction(f"Add “{word}” to my dictionary")
                act.triggered.connect(lambda _c=False, w=word: self.learn(w))
                put(act)
                act = menu.addAction("Ignore")
                act.triggered.connect(lambda _c=False, w=word: self.ignore(w))
                put(act)
            else:
                alt = sp.confusion(word, prev, nxt)
                if alt:
                    act = menu.addAction(f"{alt}  (fits this sentence)")
                    f = act.font()
                    f.setBold(True)
                    act.setFont(f)
                    act.triggered.connect(lambda _c=False, c=cur, t=alt: self.replace(c, t))
                    put(act)
                    act = menu.addAction("Ignore")
                    act.triggered.connect(lambda _c=False, w=word: self.ignore(w))
                    put(act)
        if sp is not None and not sp.full:
            act = menu.addAction("Better suggestions – get the word lists (6 MB, once)…")
            act.triggered.connect(self.get_lists)
            put(act)
        if added:
            menu.insertSeparator(first)
        menu.addSeparator()
        act = menu.addAction("Check spelling as I type")
        act.setCheckable(True)
        act.setChecked(enabled())
        act.toggled.connect(self.switch)
        return menu

    def show(self, pos):
        menu = self.build(pos)
        menu.exec(self.edit.mapToGlobal(pos))
        menu.deleteLater()

    def replace(self, cur, text):
        cur.beginEditBlock()
        cur.insertText(text)
        cur.endEditBlock()

    def _redo_all(self):
        from PySide6.QtWidgets import QApplication
        for w in QApplication.allWidgets():
            h = getattr(w, "_udp_spell", None)
            if h is not None:
                h.rehighlight()

    def learn(self, word):
        spelling.get().add_word(word)
        self._redo_all()

    def ignore(self, word):
        spelling.get().ignore(word)
        self._redo_all()

    def switch(self, on):
        s = config.load()
        s.spell_check = bool(on)
        config.save(s)
        self._redo_all()

    def get_lists(self):
        from PySide6.QtWidgets import QMessageBox
        from .bridge import run_in_thread
        win = self.edit.window()

        def done(_r=None):
            self._redo_all()
            QMessageBox.information(win, "Spelling", "The word lists are ready – suggestions now weigh the "
                                                     "sentence around each word.")

        def failed(msg):
            QMessageBox.warning(win, "Spelling", f"The word lists couldn't be got ({msg}).\nThe basic list keeps "
                                                 "working.")

        def fetch():
            spelling.download()
            spelling.reload()                                  # (made here, not in the window's thread)
        run_in_thread(fetch, on_done=done, on_error=failed)


def install(edit) -> None:
    """Spelling as you type in a QPlainTextEdit / QTextEdit (once; harmless to call again)."""
    if getattr(edit, "_udp_spell", None) is not None or not isinstance(edit, (QPlainTextEdit, QTextEdit)):
        return
    edit._udp_spell = SpellHighlighter(edit.document())
    edit._udp_spell_menu = _Menu(edit)            # (the speller is made when there is text to check – Phase 92)


def ask_text(parent, title: str, label: str, text: str = "") -> tuple[str, bool]:
    """QInputDialog.getMultiLineText with spelling as you type."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    lay = QVBoxLayout(dlg)
    if label:
        lay.addWidget(QLabel(label))
    ed = QPlainTextEdit(text)
    ed.setMinimumSize(360, 140)
    install(ed)
    lay.addWidget(ed)
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.accepted.connect(dlg.accept)
    box.rejected.connect(dlg.reject)
    lay.addWidget(box)
    ed.setFocus()
    dlg._udp_edit = ed
    ok = dlg.exec() == QDialog.Accepted
    return ed.toPlainText(), ok
