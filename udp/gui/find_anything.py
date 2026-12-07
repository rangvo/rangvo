"""Find anything (Phase 87) – one box for every tool, action and file.

Ctrl+K (Phase 106; Ctrl+Shift+F too), or the "Find anything" box at the top of the side bar. Type "compress", "sign",
"subtitles", "make pdf smaller", "mp3" … : the tools come first (udp/commands.py – Enter or a click takes you there),
then your files (downloads and Library, as Phase 43's "Find your files" did – open, or right-click for what to do with
them). Before anything is typed it shows the tools you used last and a few to try. Nothing leaves the PC."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QLabel, QLineEdit, QListWidgetItem, QStyle, QStyledItemDelegate

from .. import app_keys, commands
from . import theme
from .global_search import GlobalSearch, _elide, _icon_name

ROLE_KIND = Qt.UserRole + 1          # "tool", "file", "head"
ROLE_SUB = Qt.UserRole + 2           # the second, quieter line


class _Rows(QStyledItemDelegate):
    """A result: the icon, the name, and under it where it is and what it does (quieter). Section heads small."""

    def sizeHint(self, opt, index):
        if index.data(ROLE_KIND) == "head":
            return QSize(10, 26)
        return QSize(10, 48)

    def paint(self, p, opt, index):
        kind = index.data(ROLE_KIND)
        r = opt.rect
        p.save()
        if kind == "head":
            f = QFont(opt.font)
            f.setPointSizeF(max(7.5, f.pointSizeF() - 1))
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor(theme.MUTED))
            p.drawText(r.adjusted(12, 6, -8, 0), Qt.AlignLeft | Qt.AlignVCenter, index.data(Qt.DisplayRole).upper())
            p.restore()
            return
        sel = bool(opt.state & QStyle.State_Selected)
        if sel:
            p.fillRect(r.adjusted(4, 1, -4, -1), QColor(theme.SELECT))
        elif opt.state & QStyle.State_MouseOver:
            p.fillRect(r.adjusted(4, 1, -4, -1), opt.palette.color(QPalette.AlternateBase))
        icon = index.data(Qt.DecorationRole)
        if icon is not None:
            icon.paint(p, QRect(r.left() + 14, r.top() + 13, 22, 22))
        text_c = QColor(theme.SEL_TEXT if sel else theme.TEXT)
        sub_c = QColor(theme.SEL_TEXT if sel else theme.MUTED)
        f = QFont(opt.font)
        f.setPointSizeF(f.pointSizeF() + 0.5)
        if kind == "tool":
            f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(text_c)
        left = r.left() + 48
        p.drawText(QRect(left, r.top() + 5, r.width() - 60, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(index.data(Qt.DisplayRole), Qt.ElideRight, r.width() - 60))
        f2 = QFont(opt.font)
        f2.setPointSizeF(max(7.5, f2.pointSizeF() - 0.5))
        p.setFont(f2)
        p.setPen(sub_c)
        p.drawText(QRect(left, r.top() + 26, r.width() - 60, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(index.data(ROLE_SUB) or "", Qt.ElideRight, r.width() - 60))
        p.restore()


class FindAnything(GlobalSearch):
    """The tools and actions first, then the files (the Phase 43 dialog it grew from does the files)."""

    def __init__(self, win, text: str = ""):
        super().__init__(win, win.m, win.library(), win.open_file_in_app, win.show_page)
        self.win = win
        self.setWindowTitle("Find anything")
        self.resize(700, 540)
        self.box.setPlaceholderText("Find a tool or a file…   e.g. compress, sign, subtitles, mp3, merge")
        f = self.box.font()
        f.setPointSizeF(f.pointSizeF() + 2)
        self.box.setFont(f)
        self.box.setMinimumHeight(40)
        self.box.addAction(theme.icon("magnify", theme.MUTED), QLineEdit.LeadingPosition)
        self.box.installEventFilter(self)                      # (↑ ↓ choose while the words are typed)
        self.list.setItemDelegate(_Rows(self.list))
        self.list.setWordWrap(False)
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(False)
        self.hint.setText("")
        self.tools: list = []
        self.only_files = False
        self._search(text)
        if text:
            self.box.setText(text)
        self.box.setFocus()
        self.box.end(False)                                  # (typing goes on after it, nothing selected)

    def showEvent(self, e):
        super().showEvent(e)
        # Phase 106: a letter typed on the side menu opened it – the caret after it, nothing selected, so the next
        # letters go on from there (focusing the box on showing would otherwise select what is in it)
        QTimer.singleShot(0, lambda: (self.box.deselect(), self.box.end(False)))

    # ------------------------------------------------------------------ the list
    def _head(self, text: str):
        it = QListWidgetItem(text)
        it.setData(ROLE_KIND, "head")
        it.setFlags(Qt.NoItemFlags)
        self.list.addItem(it)

    def _tool(self, c: commands.Command):
        it = QListWidgetItem(theme.icon(c.icon), c.title)
        it.setData(ROLE_KIND, "tool")
        it.setData(ROLE_SUB, f"{c.where}  ·  {c.tip}" if c.tip else c.where)
        it.setData(Qt.UserRole, c)
        it.setToolTip(f"{c.title}\n{c.where}\n{c.tip}")
        self.list.addItem(it)

    def _search(self, text):
        q = (text or "").strip()
        self.list.clear()
        recent = list(getattr(self.win.s, "find_recent", []) or [])
        if not q:
            self._hits = []
            self.tools = []
            if self.only_files:
                self.hint.setText("Type a few words of the file's name – your downloads and your Library.")
                return
            shown = [c for c in (commands.by_id(i) for i in recent) if c is not None][:5]
            if shown:
                self._head("Used lately")
                for c in shown:
                    self._tool(c)
            self._head("Try")
            for cid in commands.SUGGEST:
                c = commands.by_id(cid)
                if c is not None and c not in shown:
                    self._tool(c)
            keys = (app_keys.keys(self.win.s, "app.global_search") or [""])[0]
            self.hint.setText("Type what you want to do – or a file's name. ↑ ↓ to choose, Enter to go."
                              + (f"   {keys} opens this from anywhere." if keys else ""))
            self._select_first()
            return
        self.tools = [] if self.only_files else commands.search(q, 8, recent)
        try:
            from ..search_index import find
            self._hits = find(q, self.m.list_items(), self.lib.all())[:12]
        except Exception:  # noqa: BLE001 - a search box must never crash the app
            self._hits = []
        if self.tools:
            self._head("Tools & actions")
            for c in self.tools:
                self._tool(c)
        if self._hits:
            self._head("Your files")
            for h in self._hits:
                tag = h.source if (h.source == "Library" or h.status == "completed") else f"{h.source} · {h.status}"
                it = QListWidgetItem(theme.icon(_icon_name(h.path, h.source)), h.title)
                it.setData(ROLE_KIND, "file")
                it.setData(ROLE_SUB, f"{tag}  ·  {_elide(h.subtitle, 90)}"
                           + ("" if h.exists or not h.path else "  ·  the file is no longer there"))
                it.setData(Qt.UserRole, h)
                it.setToolTip(f"{h.title}\n{h.path or h.subtitle}\n{h.source}")
                self.list.addItem(it)
        if not self.tools and not self._hits:
            self.hint.setText(f"Nothing found for “{q}”. Try other words – what you want to do (compress, sign, "
                              "convert, record) or a file's name.")
        else:
            n_t, n_f = len(self.tools), len(self._hits)
            self.hint.setText(", ".join(x for x in (f"{n_t} tool(s)" if n_t else "", f"{n_f} file(s)" if n_f else "")
                                        if x) + " – Enter opens the first, ↑ ↓ to choose")
        self._select_first()

    def _select_first(self):
        for i in range(self.list.count()):
            if self.list.item(i).data(ROLE_KIND) in ("tool", "file"):
                self.list.setCurrentRow(i)
                return

    # ------------------------------------------------------------------ keys: ↑ ↓ move while typing
    def eventFilter(self, obj, e):
        if obj is self.box and e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Down, Qt.Key_Up):
            self._step(1 if e.key() == Qt.Key_Down else -1)
            return True
        return super().eventFilter(obj, e)

    def _step(self, step: int):
        i = self.list.currentRow()
        n = self.list.count()
        for _ in range(n):
            i = (i + step) % max(1, n)
            if self.list.item(i).data(ROLE_KIND) in ("tool", "file"):
                self.list.setCurrentRow(i)
                break

    def keyPressEvent(self, e):
        super(GlobalSearch, self).keyPressEvent(e)

    # ------------------------------------------------------------------ going there
    def _open(self, item=None):
        it = item or self.list.currentItem()
        if it is None or it.data(ROLE_KIND) == "head":
            self._select_first()
            it = self.list.currentItem()
        if it is None:
            return
        if it.data(ROLE_KIND) == "file":
            return super()._open(it)
        c: commands.Command = it.data(Qt.UserRole)
        if c.target == "action:files":                        # (a file: stay here, only the files)
            self.only_files = True
            self.box.clear()
            self.box.setPlaceholderText("Type the name of your file…")
            self._search("")
            return
        rec = [c.id] + [i for i in (self.win.s.find_recent or []) if i != c.id]
        self.win.s.find_recent = rec[:8]
        try:
            from .. import config
            config.save(self.win.s)
        except Exception:  # noqa: BLE001 - remembering is a nicety
            pass
        self.accept()
        self.win.statusBar().clearMessage()
        msg = self.win.go(c.target)
        if msg:
            self.win.statusBar().showMessage(msg, 12000)


class SideFind(QLabel):
    """The "Find anything" box at the top of the side bar: a click (or Ctrl+K) opens Find anything. Phase 106: it
    takes the keyboard too – Tab to it and type, and the letters go straight into Find anything's box."""

    def __init__(self, win, keys: str = "Ctrl+K"):
        super().__init__(objectName="sideFind")
        self.win = win
        self.setCursor(Qt.PointingHandCursor)
        self.set_keys(keys)
        self.setFocusPolicy(Qt.StrongFocus)

    def keyPressEvent(self, e):
        text = e.text()
        if text and text.isprintable() and not text.isspace() and not (e.modifiers() & (Qt.ControlModifier |
                                                                                       Qt.AltModifier)):
            self.win.find_anything(text)                     # (the first letter is kept – typing goes on there)
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_Down):
            self.win.find_anything()
        else:
            super().keyPressEvent(e)

    def set_keys(self, keys: str):
        self.setText("Find anything…")
        self._keys = keys
        self.setToolTip(f"Find anything ({keys})")
        self.update()

    def paintEvent(self, e):
        from PySide6.QtGui import QPainter
        super().paintEvent(e)
        p = QPainter(self)
        theme.icon("magnify", "NAV_MUTED").paint(p, QRect(10, (self.height() - 16) // 2, 16, 16))
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1.5))
        keys = self._keys.replace("Ctrl+Shift+", "Ctrl+⇧")
        room = self.width() - 32 - self.fontMetrics().horizontalAdvance(self.text()) - 18
        p.setFont(f)
        if keys and p.fontMetrics().horizontalAdvance(keys) <= room:      # (only when it fits beside the words)
            p.setPen(QColor(theme.NAV_MUTED))
            p.drawText(self.rect().adjusted(0, 0, -10, 0), Qt.AlignRight | Qt.AlignVCenter, keys)
        p.end()

    def mousePressEvent(self, e):
        self.win.find_anything()


