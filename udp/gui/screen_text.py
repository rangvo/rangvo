"""Phase 75 – Copy text from the screen: drag a box around anything on the screen (a picture, a video frame, a
locked PDF, an error message, a scanned page someone shared) and its text is read (ocr.read_image – Auto: Tesseract,
PaddleOCR when it reads badly) and copied.

* `start(parent, settings)` – the app's windows step aside, the screens are photographed, `SnipOverlay` shows that
  picture dimmed; drag a box (Esc or right-click: cancel).
* `ScreenTextDialog` – the text, already copied; words the reader isn't sure of are marked (yellow) – right-click one
  for the dictionary's suggestion (quick correction); another language → Read again; Copy.

Started from the tray menu, Ctrl+Alt+T in the app, Ctrl+Alt+T anywhere in Windows (gui/hotkey.py) and the OCR tool.
New controls only, in the app's present look."""
from __future__ import annotations

import os

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap, QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QTextEdit,
                               QVBoxLayout, QWidget)

from . import theme
from .bridge import run_in_thread

LANG_CHOICES = [("Automatic", ["auto"]), ("English", ["eng"]), ("Hindi", ["hin"]), ("Bengali", ["ben"]),
                ("English + Hindi", ["eng", "hin"]),
                ("English + Bengali", ["eng", "ben"]), ("French", ["fra"]), ("German", ["deu"]),
                ("Spanish", ["spa"])]
_open: list = []          # (the dialogs alive – not collected while shown)


def grab_screens():
    """[(screen geometry in desktop coordinates, its picture in real pixels)] – every screen."""
    out = []
    for sc in QGuiApplication.screens():
        out.append((sc.geometry(), sc.grabWindow(0)))
    return out


def crop(shots, rect: QRect) -> QImage:
    """The part of the screens inside rect (desktop coordinates) – from the screen holding most of it, in its real
    pixels (a high-dpi screen gives a sharper picture)."""
    best = max(shots, key=lambda s: s[0].intersected(rect).width() * s[0].intersected(rect).height())
    geo, pix = best
    part = rect.intersected(geo)
    if part.isEmpty():
        return QImage()
    k = pix.width() / max(1, geo.width())
    src = QRect(round((part.x() - geo.x()) * k), round((part.y() - geo.y()) * k),
                round(part.width() * k), round(part.height() * k))
    return pix.copy(src).toImage()


class SnipOverlay(QWidget):
    """The screens' picture, dimmed; drag a box. chosen(QRect in desktop coordinates) / cancelled."""
    chosen = Signal(QRect)
    cancelled = Signal()

    def __init__(self, shots):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.shots = shots
        area = QRect()
        for geo, _p in shots:
            area = area.united(geo)
        self.area = area
        self.setGeometry(area)
        self.setCursor(Qt.CrossCursor)
        self.start: QPoint | None = None
        self.end: QPoint | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        # 106.1 (the owner: "the Ctrl+Alt+T screen gets stuck"): Windows often doesn't give the keyboard to a window
        # a hotkey opened, so Esc never reached it. Esc is also watched directly (Windows' own key state, 20 times a
        # second); a right-click or the Cancel button closes it too; after two minutes untouched it closes by itself.
        self._esc = QTimer(self, interval=50)
        self._esc.timeout.connect(self._watch_keys)
        self._idle = QTimer(self, singleShot=True, interval=120_000)
        self._idle.timeout.connect(self._cancel)
        self._done = False
        self.cancel_b = QPushButton("Cancel", self)
        self.cancel_b.setCursor(Qt.PointingHandCursor)
        self.cancel_b.setStyleSheet("QPushButton { background: rgba(20,20,24,0.85); color: white; border: 1px solid "
                                    "rgba(255,255,255,0.35); border-radius: 13px; padding: 4px 16px; }"
                                    "QPushButton:hover { background: rgba(60,60,70,0.95); }")
        self.cancel_b.clicked.connect(self._cancel)

    def showEvent(self, e):
        super().showEvent(e)
        self.cancel_b.adjustSize()
        primary = QGuiApplication.primaryScreen().geometry().translated(-self.area.topLeft())
        self.cancel_b.move(primary.center().x() - self.cancel_b.width() // 2, primary.top() + 76)
        self._esc.start()
        self._idle.start()
        self.activateWindow()
        self.raise_()
        self.setFocus(Qt.ActiveWindowFocusReason)

    def _watch_keys(self):
        if os.name != "nt":
            return
        try:
            import ctypes
            if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:      # VK_ESCAPE is down
                self._cancel()
        except Exception:  # noqa: BLE001  (no key state: Esc, right-click and Cancel still work)
            self._esc.stop()

    def sel(self) -> QRect:
        if self.start is None or self.end is None:
            return QRect()
        return QRect(self.start, self.end).normalized()

    def paintEvent(self, _e):
        p = QPainter(self)
        for geo, pix in self.shots:
            p.drawPixmap(geo.translated(-self.area.topLeft()), pix)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        r = self.sel()
        if not r.isEmpty():
            local = r.translated(-self.area.topLeft())
            for geo, pix in self.shots:                       # (the chosen part shown bright)
                g = geo.translated(-self.area.topLeft())
                inter = local.intersected(g)
                if not inter.isEmpty():
                    k = pix.width() / max(1, geo.width())
                    src = QRect(round((inter.x() - g.x()) * k), round((inter.y() - g.y()) * k),
                                round(inter.width() * k), round(inter.height() * k))
                    p.drawPixmap(inter, pix, src)
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.drawRect(local.adjusted(0, 0, -1, -1))
        else:
            p.setPen(QColor("#ffffff"))
            f = p.font()
            f.setPointSizeF(12)
            p.setFont(f)
            primary = QGuiApplication.primaryScreen().geometry().translated(-self.area.topLeft())
            p.drawText(primary.adjusted(0, 40, 0, 0), Qt.AlignHCenter | Qt.AlignTop,
                       "Drag a box around the text  ·  Esc or right-click to cancel")
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self._cancel()
            return
        self.start = self.end = e.globalPosition().toPoint()
        self.update()

    def mouseMoveEvent(self, e):
        self._idle.start()
        if self.start is not None:
            self.end = e.globalPosition().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self.start is None:
            return
        self.end = e.globalPosition().toPoint()
        r = self.sel()
        if r.width() < 6 or r.height() < 6:
            self.start = self.end = None
            self.update()
            return
        self._finish()
        try:
            self.chosen.emit(r)                       # (the box's picture was taken before – the reading runs in
        finally:                                      #  the background, the overlay is already gone)
            self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self._cancel()

    def _finish(self):
        self._done = True
        self._esc.stop()
        self._idle.stop()
        try:
            self.releaseMouse()
            self.releaseKeyboard()
        except RuntimeError:
            pass
        self.hide()

    def _cancel(self):
        if self._done:
            return
        self._finish()
        try:
            self.cancelled.emit()
        finally:
            self.close()


def _rgb(img: QImage):
    import numpy as np
    img = img.convertToFormat(QImage.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    arr = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)[:, :w * 3]
    return arr.reshape(h, w, 3).copy()


class _Text(QTextEdit):
    """The text; right-click on a marked word offers the dictionary's suggestion."""

    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog

    def contextMenuEvent(self, e):
        cur = self.cursorForPosition(e.pos())
        cur.select(QTextCursor.WordUnderCursor)
        word = cur.selectedText()
        m = self.createStandardContextMenu()
        sug = self.dialog.suggestion_for(word)
        was = self.dialog.read_as(word)
        if was:                                          # (Phase 96: a restored word – what was read is one click away)
            first = m.actions()[0] if m.actions() else None
            info = m.addAction(f"Restored – the reader saw “{was}”")
            info.setEnabled(False)
            back = m.addAction(theme.icon("undo"), f"Use “{was}” as it was read")
            back.triggered.connect(lambda: self.dialog.replace_word(cur, was))
            if first is not None:
                for a in (info, back):
                    m.removeAction(a)
                    m.insertAction(first, a)
                m.insertSeparator(first)
        if sug:
            first = m.actions()[0] if m.actions() else None
            a = m.addAction(theme.icon("auto-fix"), f"Change to “{sug}”")
            a.triggered.connect(lambda: self.dialog.replace_word(cur, sug))
            if first is not None:
                m.removeAction(a)
                m.insertAction(first, a)
                m.insertSeparator(first)
        m.exec(e.globalPos())


class ScreenTextDialog(QDialog):
    def __init__(self, image: QImage, settings, parent=None):
        super().__init__(parent, Qt.Window | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("Text from the screen")
        self.setWindowIcon(theme.icon("text-recognition"))
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(640, 420)
        self.s = settings
        self.image = image
        self.result: dict = {}
        lay = QVBoxLayout(self)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        pm = QPixmap.fromImage(image)
        if pm.height() > 130 or pm.width() > 600:
            pm = pm.scaled(600, 130, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.pic.setPixmap(pm)
        lay.addWidget(self.pic)
        self.text = _Text(self)
        self.text.setPlaceholderText("Reading…")
        lay.addWidget(self.text, 1)
        self.status = QLabel("Reading…", objectName="hint", wordWrap=True)
        self.status.setMinimumHeight(self.status.fontMetrics().lineSpacing() * 2 + 6)   # (two lines always fit)
        lay.addWidget(self.status)
        row = QHBoxLayout()
        row.addWidget(QLabel("Language"))
        self.lang = QComboBox()
        for label, codes in LANG_CHOICES:
            self.lang.addItem(label, codes)
        want = list(getattr(settings, "screen_text_langs", None) or ["auto"])
        if not getattr(settings, "screen_text_auto_v96", True):      # (Phase 96: the old default → Automatic)
            settings.screen_text_auto_v96 = True
            if want == ["eng"]:
                want = ["auto"]
                settings.screen_text_langs = want
        i = next((n for n, (_l, c) in enumerate(LANG_CHOICES) if c == want), 0)
        self.lang.setCurrentIndex(i)
        row.addWidget(self.lang)
        self.again = QPushButton(theme.icon("refresh"), "Read again")
        self.again.setToolTip("Read it again in the language chosen")
        self.again.clicked.connect(self.read)
        row.addWidget(self.again)
        row.addStretch(1)
        self.copy_b = QPushButton(theme.icon("content-copy"), "Copy")
        self.copy_b.clicked.connect(self.copy)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row.addWidget(self.copy_b)
        row.addWidget(close)
        lay.addLayout(row)
        _open.append(self)
        self.destroyed.connect(lambda *_a, d=self: _open.remove(d) if d in _open else None)

    # ------------------------------------------------------------ reading
    def read(self):
        codes = self.lang.currentData() or ["auto"]
        self.s.screen_text_langs = list(codes)
        engine = getattr(self.s, "ocr_engine", "auto")
        self.again.setEnabled(False)
        self.status.setText("Reading…")
        rgb = _rgb(self.image)

        def work():
            from .. import ocr
            return ocr.read_image(rgb, codes, engine)

        def done(r):
            try:
                self.again.setEnabled(True)
            except RuntimeError:
                return
            self.show_result(r)

        def fail(msg):
            try:
                self.again.setEnabled(True)
                self.status.setText(f"Couldn't read it: {msg}")
            except RuntimeError:
                pass
        run_in_thread(work, done, fail)

    def show_result(self, r: dict):
        self.result = r
        self.text.setPlainText(r.get("text", ""))
        self._mark()
        eng = "PaddleOCR" if r.get("engine") == "paddle" else "Tesseract"
        if not r.get("text", "").strip():
            self.status.setText(f"No text found ({eng}). Try another language, or a bigger box.")
            return
        self.copy()
        self.status.setText(f"Read with {eng} · copied to the clipboard" + self._findings(r))

    @staticmethod
    def _findings(r: dict) -> str:
        """Phase 96: what the reader found besides plain text – said in a few words."""
        parts = []
        langs = [n for n in r.get("languages", []) if n != "eng"]
        if langs:
            from ..ocr import NAMES
            parts.append("also " + ", ".join(NAMES.get(c, c) for c in langs))
        f = r.get("fixed") or {}
        if f.get("restored"):
            parts.append(f"{f['restored']} restored (blue)")
        n = r.get("doubtful", 0)
        if n:
            parts.append(f"{n} to check (yellow)")
        if f.get("hidden"):
            parts.append("hidden under a dark spot: marked [hidden]")
        if f.get("unreadable"):
            parts.append("unreadable parts left out")
        if r.get("missing"):
            parts.append("a line in Hindi or Bengali – add the language in Settings → OCR")
        return (" · " + " · ".join(parts) + " – right-click a marked word") if parts else ""

    def _doubtful(self) -> list[dict]:
        from ..handwriting import DOUBTFUL
        return [w for ln in self.result.get("lines", []) for w in ln.get("words", [])
                if not w.get("known", True) or w.get("score", 1.0) < DOUBTFUL]

    def _restored(self) -> list[dict]:
        return [w for ln in self.result.get("lines", []) for w in ln.get("words", [])
                if w.get("status") == "restored"]

    def _mark(self):
        """Doubtful words get a yellow background; restored ones (Phase 96) a blue one; "[unreadable]" and
        "[hidden]" are grey and slanted. Each word is marked where it stands – the same word elsewhere is not
        (a word restored on one line was coloured on every line)."""
        from PySide6.QtGui import QTextCursor

        from ..restore import HIDDEN, UNREADABLE
        doc = self.text.document()
        fmts = {}
        for key, back, fore, italic in (("doubtful", "#fff3b0", "#1b1b1b", False),
                                        ("restored", "#d7e9ff", "#1b1b1b", False),
                                        ("marker", None, "#8a8a8a", True)):
            f = QTextCharFormat()
            if back:
                f.setBackground(QColor(back))
            f.setForeground(QColor(fore))
            f.setFontItalic(italic)
            fmts[key] = f
        full = self.text.toPlainText()
        start = 0
        for ln in self.result.get("lines", []):
            line = ln.get("text", "")
            at = full.find(line, start) if line else -1
            if at < 0:
                continue
            pos = 0
            for w in ln.get("words", []):
                st = w.get("status")
                t = (w.get("text") or "").strip() or (UNREADABLE if st == "unreadable" else HIDDEN if st == "hidden"
                                                      else "")
                if not t:
                    continue
                k = line.find(t, pos)
                if k < 0:
                    continue
                pos = k + len(t)
                kind = "marker" if t in (UNREADABLE, HIDDEN) else "restored" if st == "restored" else \
                    "doubtful" if (st == "doubtful" or (st is None and not w.get("known", True))) else ""
                if kind:
                    cur = QTextCursor(doc)
                    cur.setPosition(at + k)
                    cur.setPosition(at + k + len(t), QTextCursor.KeepAnchor)
                    cur.mergeCharFormat(fmts[kind])
            start = at + len(line)

    def read_as(self, word: str) -> str:
        """Phase 96: what the reader saw where a restored word now stands ("" for other words)."""
        word = word.strip()
        for w in self._restored():
            core = w["text"].strip("\"'“”‘’()[]{}<>.,;:!?")
            if word and (word == core or word == w["text"] or word in core.split()):
                return (w.get("was") or "").strip()
        return ""

    def suggestion_for(self, word: str) -> str:
        word = word.strip()
        for w in self._doubtful():
            core = w["text"].strip("\"'“”‘’()[]{}<>.,;:!?")
            if word and (word == core or word == w["text"]) and w.get("suggestion"):
                return w["suggestion"].strip("\"'“”‘’()[]{}<>.,;:!?")
        return ""

    def replace_word(self, cur: QTextCursor, new: str):
        cur.beginEditBlock()
        cur.insertText(new, QTextCharFormat())
        cur.endEditBlock()
        self.copy()
        self.status.setText(self.status.text().split(" · copied")[0] + " · corrected and copied again")

    def copy(self):
        QApplication.clipboard().setText(self.text.toPlainText())


def start(parent=None, settings=None) -> None:
    """Copy text from the screen: step the app's windows aside, photograph the screens, let a box be dragged."""
    from .. import config
    s = settings or config.load()
    hidden = []
    for w in QApplication.topLevelWidgets():
        if w.isVisible() and not isinstance(w, (SnipOverlay, ScreenTextDialog)) and w.windowType() in (
                Qt.Window, Qt.Dialog) and not w.isMinimized():
            hidden.append(w)
    for w in hidden:
        w.setWindowOpacity(0.0)                     # (out of the picture without losing its place / state)

    def back():
        for w in hidden:
            try:
                w.setWindowOpacity(1.0)
            except RuntimeError:
                pass

    def snap():
        try:                                        # (106.1: whatever fails, the app's windows come back)
            shots = grab_screens()
        finally:
            back()
        if not shots:
            return
        ov = SnipOverlay(shots)

        def chosen(rect):
            img = crop(shots, rect)
            if img.isNull():
                return
            dlg = ScreenTextDialog(img, s, None)
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            dlg.read()
        ov.chosen.connect(chosen)
        ov.show()
        ov.raise_()
        ov.activateWindow()
        _open.append(ov)
        ov.destroyed.connect(lambda *_a, o=ov: _open.remove(o) if o in _open else None)
    QTimer.singleShot(220 if hidden else 0, snap)
