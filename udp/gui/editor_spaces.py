"""The Editor's workspaces (Phase 89) – the panels that only one workspace shows.

Edit is the editor as it was (library · monitor · the picked clip · timeline). The others put one job in front:

* **Colour** – the picture large with its scopes; the colour controls in a row under it; on the left the clips as
  pictures (a click picks one) or the looks shown on the clip's own frame (Phase 90); Before (hold), Split (before |
  after), Copy to all, Match to another clip.
* **Audio** – the mixer on the left; on the right the picked clip's sound (volume, fades, balance, effects) and the
  sound tools (voice-over, music down under speech, line up, equal loudness, loudness of the timeline).
* **Text & captions** – every caption as a line you can edit (a click jumps to it), "Make captions from the speech",
  find a word, save an .srt; on the right the caption looks (one click for all captions) and the picked title.
* **Export** – one click for where the video goes (YouTube, Reels / Shorts, Instagram, WhatsApp, best quality,
  custom), its name and folder, the captions as an .srt too, about how big it will be.

The controls are the editor's own (the same widgets move between Edit and a workspace – see EditorTab._arrange), so
nothing is done twice and every setting stays in step."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import (QCheckBox, QDialogButtonBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSizePolicy,
                               QSlider, QToolButton, QVBoxLayout, QWidget)

from .. import vauto, vcaptions
from .. import vedit as ve
from . import ready, theme


def scroll(inner: QWidget) -> QScrollArea:
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setFrameShape(QFrame.NoFrame)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sc.setWidget(inner)
    return sc


def heading(text: str) -> QLabel:
    return QLabel(text, objectName="sectionTitle")


def tool_row(icon: str, text: str, fn) -> QPushButton:
    b = QPushButton(theme.icon(icon), text, objectName="toolRow")
    b.setFocusPolicy(Qt.NoFocus)
    b.clicked.connect(fn)
    return b


# ---------------------------------------------------------------- Colour
class ColourDock(QFrame):
    """Under the picture in the Colour workspace: the colour controls side by side."""

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="wsDock")
        self.ed = editor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)
        self.holder = QHBoxLayout()                       # (the colour controls come here – EditorTab._arrange)
        self.holder.setSpacing(10)
        self.hint = QLabel("Pick a clip on the left to change its colour", objectName="hint")
        self.hint.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.hint)
        self.tabs = QWidget()                             # (30 Dec 2026: on a low screen one part at a time – the picture gets the room)
        tl = QHBoxLayout(self.tabs)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(2)
        tl.addSpacing(14)                                 # (Clip / Group / Whole film and Auto come before it)
        self.tab_b = []
        from PySide6.QtWidgets import QButtonGroup
        grp = QButtonGroup(self)
        for i, text in enumerate(("Light and colour", "One colour", "Looks", "Wheels", "Curves")):
            b = QToolButton(objectName="wsButton")
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _c=False: self.show_parts())
            grp.addButton(b)
            tl.addWidget(b)
            self.tab_b.append(b)
        tl.addStretch(1)
        self.tab_row = tl                                 # (Reset comes to its end – EditorTab._arrange)
        lay.addWidget(self.tabs)
        lay.addLayout(self.holder, 1)

    def refresh(self):
        self.hint.setVisible(not self.ed._grade_ids())
        self.show_parts()

    def show_parts(self, low: bool | None = None) -> None:
        """All parts side by side where there is room; else the one picked above."""
        if low is not None:
            self.low = low
        if self.ed.colour_box.parentWidget() is not self:          # (the controls are at the right of the picture now)
            return
        self.tabs.setVisible(self.low and bool(self.ed._grade_ids()))
        for part, b in zip(self.ed.colour_parts, self.tab_b):
            part.setVisible(not self.low or b.isChecked())

    low = False


class OneColour(QWidget):
    """Change one colour of the picture (30 Dec 2026): Pick, a click on it – the sky, a shirt – then its own sliders. Each
    picked colour stays as a round button; the rest of the picture is not touched."""
    ROWS = (("colour", "Colour", -100, 100, 0), ("stronger", "Stronger", -100, 100, 0),
            ("brighter", "Brighter", -100, 100, 0), ("wide", "Range", 0, 100, 25))
    MOST = 6

    def __init__(self, editor, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QDoubleSpinBox
        from .editor_parts import SlideRow
        self.ed, self.ones, self.at, self._filling = editor, [], 0, False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(4)
        self.dots = QHBoxLayout()
        self.dots.setSpacing(2)
        self.hint = QLabel("Pick, then click a colour", objectName="hint")
        self.off_b = QToolButton()
        self.off_b.setIcon(theme.icon("close"))
        self.off_b.setToolTip("Leave this colour alone again")
        self.off_b.clicked.connect(self.remove)
        self.show_b = QToolButton()
        self.show_b.setIcon(theme.icon("eye-outline"))
        self.show_b.setToolTip("Hold to see what changes")
        self.show_b.pressed.connect(lambda: self._look(True))
        self.show_b.released.connect(lambda: self._look(False))
        self.pick_b = QPushButton(theme.icon("eyedropper"), "Pick")
        self.pick_b.setToolTip("Then click a colour in the picture")
        self.pick_b.setCheckable(True)
        self.pick_b.toggled.connect(self._picking)
        top.addLayout(self.dots)
        top.addWidget(self.hint)
        top.addStretch(1)
        for b in (self.show_b, self.off_b, self.pick_b):
            top.addWidget(b)
        lay.addLayout(top)
        grid = QGridLayout()
        grid.setVerticalSpacing(2)
        lay.addLayout(grid)
        lay.addStretch(1)
        self.grid, self.rows = grid, {}
        for i, (k, label, lo, hi, start) in enumerate(self.ROWS):
            sp = QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=5, decimals=0)
            sp.setKeyboardTracking(False)
            sp.valueChanged.connect(lambda v, k=k: self._changed(k, v / 100))
            r = self.rows[k] = SlideRow(label, sp, start)
            r.slider.sliderReleased.connect(editor._grade_commit)
            grid.addWidget(r, i, 0)
        grid.setHorizontalSpacing(24)
        self.dot_b: list = []
        self.show_ones([])

    def lay_rows(self, wide: int) -> None:
        """One slider a row, or two (a low screen, controls below)."""
        for i, r in enumerate(self.rows.values()):
            self.grid.addWidget(r, i // wide, i % wide)

    def show_ones(self, ones: list) -> None:
        """The picked colours of the place the controls are at, and the sliders of the one you work on."""
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
        ones = [dict(o) for o in ones]
        self.at = max(0, min(self.at, len(ones) - 1))
        if [o.get("rgb") for o in ones] != [o.get("rgb") for o in self.ones] or len(self.dot_b) != len(ones):
            for b in self.dot_b:
                self.dots.removeWidget(b)
                b.hide()
                b.deleteLater()
            self.dot_b = []
            for i, o in enumerate(ones):
                pm = QPixmap(40, 40)
                pm.fill(Qt.transparent)
                q = QPainter(pm)
                q.setRenderHint(QPainter.Antialiasing)
                q.setPen(QPen(QColor(theme.BORDER), 2))
                q.setBrush(QColor.fromRgbF(*(max(0.0, min(1.0, float(c))) for c in o.get("rgb", (0.5, 0.5, 0.5)))))
                q.drawEllipse(QRectF(3, 3, 34, 34))
                q.end()
                b = QToolButton(self)
                b.setIcon(QIcon(pm))
                b.setIconSize(QSize(20, 20))
                b.setCheckable(True)
                b.setToolTip("This colour's sliders")
                b.clicked.connect(lambda _c=False, i=i: self._go(i))
                self.dots.addWidget(b)
                self.dot_b.append(b)
        self.ones = ones
        for i, b in enumerate(self.dot_b):
            b.setChecked(i == self.at)
        some = bool(ones)
        self.hint.setVisible(not some)
        for w in (*self.rows.values(), self.off_b, self.show_b):
            w.setVisible(some)
        self.pick_b.setEnabled(len(ones) < self.MOST)
        self._filling = True
        for k, r in self.rows.items():
            r.spin.setValue(round(float(ones[self.at].get(k, 0.0)) * 100) if some else r.start)
        self._filling = False

    def _go(self, i: int) -> None:
        self.at = i
        self.show_ones(self.ones)

    def _changed(self, key: str, v: float) -> None:
        if self._filling or not self.ones:
            return
        self.ones[self.at][key] = round(v, 3)
        out = [dict(o) for o in self.ones]
        self.ed._grade_edit("ones", out)
        if key == "wide":                                     # (while you change how far it goes: what it takes)
            self._look(True)

    def _look(self, on: bool) -> None:
        ed = self.ed
        ids, scope = ed._grade_ids(), ed.colour_scope
        if not ids or not self.ones:
            return
        if not on:
            ed._grade_commit()
            ed.monitor.clear_override()
            return
        out = [dict(o) for o in self.ones[:self.at + 1]]
        out[-1]["show"] = True
        ed.monitor.preview_with(lambda q: q.set_grade(ids, {"ones": out, "draft": True, "look": None, "lut": None}, scope))

    def _picking(self, on: bool) -> None:
        canvas = self.ed.monitor.canvas
        canvas.pipette = self.take if on else None
        canvas.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)
        if on:
            self.ed.say("Click a colour in the picture")

    def take(self, rgb: list) -> bool:
        """The colour clicked in the picture: a new round button with its sliders (or the one that already holds it)."""
        from .. import vgrade
        ed = self.ed
        self.pick_b.setChecked(False)
        ed._grade_commit()
        ids = ed._grade_ids()
        if not ids:
            ed.say("Pick a clip first", error=True)
            return False
        p = ed.project
        c = p.clip(ids[0])
        layers = [c.grade] if p.media_of(c).generated else [p.scope_grade(c.id, k) for k in ("clip", "group", "film")]
        which = 0 if len(layers) == 1 else ("clip", "group", "film").index(ed.colour_scope)
        one = vgrade.pick(layers, which, rgb)
        if one is None:
            ed.say("That is grey – click something with a colour", error=True)
            return False
        self.at = len(self.ones)
        ed._grade_apply({"ones": [*self.ones, one]}, "Colour picked – its sliders change only that")
        return True

    def remove(self) -> None:
        self.ed._grade_commit()
        ones = [o for i, o in enumerate(self.ones) if i != self.at]
        self.at = max(0, self.at - 1)
        self.ed._grade_apply({"ones": ones or None}, "This colour is as it was")


LYING = 92                                 # height of the clips' row under the picture


class ColourClips(QFrame):
    """Left of the picture in the Colour workspace: the clips as pictures (a click picks one), or the looks shown on
    the picked clip's own frame (a click puts one on); Before (hold), Split (before | after side by side), Copy to
    all, Match to a clip."""

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="libPage")
        from PySide6.QtWidgets import QButtonGroup, QListView, QMenu, QStackedWidget
        from .editor_parts import ClipStrip
        self.ed = editor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        tabs = QHBoxLayout()                              # (Phase 90: the clips or the looks)
        tabs.setSpacing(2)
        self.pages = QStackedWidget()
        self.tab_b: dict[str, QToolButton] = {}
        grp = QButtonGroup(self)
        for i, (key, text) in enumerate((("clips", "Clips"), ("looks", "Looks"))):
            b = QToolButton(objectName="wsButton")
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _c=False, i=i: self.show_page(i))
            grp.addButton(b)
            tabs.addWidget(b)
            self.tab_b[key] = b
        tabs.addStretch(1)
        lay.addLayout(tabs)
        self.strip = ClipStrip(editor, vertical=True)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setWidget(self.strip)
        self.pages.addWidget(sc)
        self.looks = QListWidget(objectName="libList")
        self.looks.setViewMode(QListView.IconMode)
        self.looks.setFlow(QListView.TopToBottom)
        self.looks.setWrapping(False)
        self.looks.setMovement(QListView.Static)
        self.looks.setIconSize(QSize(120, 68))
        self.looks.setSpacing(2)
        self.looks.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.looks.itemClicked.connect(self._look_picked)
        self.pages.addWidget(self.looks)
        lay.addWidget(self.pages, 1)
        self._sc, self._lay, self._tabs = sc, lay, tabs
        self._looks_key = None
        self.before_b = QPushButton(theme.icon("compare-horizontal"), "Before")
        self.before_b.setToolTip("Hold to see the clip as it was")
        self.before_b.pressed.connect(self._before)
        self.before_b.released.connect(lambda: self.ed.monitor.clear_override())
        ready.needs(self.before_b, lambda: bool(editor._grade_ids()), "Pick a clip first")
        self.split_b = QPushButton(theme.icon("compare"), "Split")
        self.split_b.setToolTip("Before | after")
        self.split_b.setCheckable(True)
        self.split_b.toggled.connect(self._split)
        ready.needs(self.split_b, lambda: bool(editor._grade_ids()), "Pick a clip first")
        self.copy_b = QPushButton(theme.icon("content-copy"), "Copy")
        self.copy_b.setToolTip("Copy this colour to every clip")
        self.copy_b.clicked.connect(self.copy_to_all)
        ready.needs(self.copy_b, lambda: bool(editor._grade_ids()), "Pick a clip first")
        self.match_b = QPushButton(theme.icon("eyedropper-variant"), "Match", objectName="plainMenu")
        self.match_b.setToolTip("Match this clip's colour to another clip")
        self.match_menu = QMenu(self)
        self.match_menu.aboutToShow.connect(self._fill_match)
        self.match_b.setMenu(self.match_menu)
        ready.needs(self.match_b, lambda: bool(editor._grade_ids()) and len(self._pictures()) > 1,
                    "Two clips are needed")
        grid = QGridLayout()                              # (two by two – the looks keep the room)
        grid.setSpacing(4)
        for i, b in enumerate((self.before_b, self.split_b, self.copy_b, self.match_b)):
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            grid.addWidget(b, i // 2, i % 2)
        self.buttons = QWidget()
        grid.setContentsMargins(0, 0, 0, 0)
        self.buttons.setLayout(grid)
        lay.addWidget(self.buttons)

    def lie(self, on: bool) -> None:
        """Under the picture (30 Dec 2026: the controls are at its right): the clips or looks in one row, their two tabs at the
        left, the buttons at the right. Else beside the picture, as before."""
        from PySide6.QtWidgets import QBoxLayout, QListView
        bars = (Qt.ScrollBarAsNeeded, Qt.ScrollBarAlwaysOff)
        self._lay.setDirection(QBoxLayout.LeftToRight if on else QBoxLayout.TopToBottom)
        self._tabs.setDirection(QBoxLayout.TopToBottom if on else QBoxLayout.LeftToRight)
        self.strip.lie(on)
        self._lay.setContentsMargins(*((6, 4, 0, 4) if on else (8, 8, 8, 8)))
        self.looks.setIconSize(QSize(78, 44) if on else QSize(120, 68))
        for w in (self._sc, self.looks):
            w.setHorizontalScrollBarPolicy(bars[0] if on else bars[1])
            w.setVerticalScrollBarPolicy(bars[1] if on else bars[0])
        self.looks.setFlow(QListView.LeftToRight if on else QListView.TopToBottom)
        self.buttons.setMinimumWidth(196 if on else 0)
        self.buttons.setMaximumWidth(196 if on else 16777215)
        self.setMaximumHeight(LYING if on else 16777215)
        self.setMinimumHeight(LYING if on else 0)

    # ---- the pages
    def show_page(self, i: int):
        self.pages.setCurrentIndex(i)
        self.tab_b["clips" if i == 0 else "looks"].setChecked(True)
        if i == 1:
            self.fill_looks()

    def refresh(self):
        self.strip.refresh()
        if self.pages.currentIndex() == 1:
            self.fill_looks()
        if self.split_b.isChecked():
            self._split(True)

    def _pictures(self):
        p = self.ed.project
        return [c for c in p.clips if p.track(c.track).kind == "video" and not p.media_of(c).generated]

    # ---- the looks, shown on the clip's own frame
    def fill_looks(self, wait: bool = False):
        """One small picture per look: the picked clip's frame at the playhead (or its middle) with the clip's
        colour and that look. Made in the background; the list is filled as they come."""
        from .. import vgrade, vquick
        ed = self.ed
        ids = ed._grade_ids()
        p = ed.project
        c = p.clip(ids[0]) if ids else None
        if c is None:
            self.looks.clear()
            self._looks_key = None
            return
        m = p.media_of(c)
        if m.generated:                                     # (Phase 137: an adjustment clip – a clip under it stands in)
            m = next((p.media_of(x) for x in reversed(p.layers_at(max(c.start, min(ed.playhead, c.end - 0.05))))
                      if not p.media_of(x).generated), None)
            if m is None:
                self.looks.clear()
                self._looks_key = None
                return
        t = ed.playhead if c.start <= ed.playhead < c.end else c.start + c.dur / 2
        src = c.inp + (t - c.start) * (c.speed or 1.0)
        scope = ed.colour_scope
        own = p.media_of(c).generated                       # (an adjustment clip is painted with its own colour only)
        layers = [dict(c.grade)] if own else [dict(p.scope_grade(c.id, k)) for k in ("clip", "group", "film")]
        n = 0 if own else ("clip", "group", "film").index(scope)
        base = layers[n]
        key = (c.id, round(src, 1), scope, json_key({"steps": layers}))
        cur = vgrade.look(base)["look"]
        if key == self._looks_key and not wait:
            self._mark(cur)
            return
        self._looks_key = key
        self.looks.clear()
        for k, name in vgrade.LOOKS.items():
            it = QListWidgetItem(name if k else "No look")
            it.setData(Qt.UserRole, k)
            it.setSizeHint(QSize(128, 92))
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.looks.addItem(it)
        self._mark(cur)

        def work():
            import numpy as np
            frames = vquick.sample_frames(m.path, max(0.0, src - 0.02), 0.5, 1, 160, m.rotate)
            if not frames:
                return []
            img = frames[0]
            px = img.reshape(-1, 3).astype(np.float32) / 255.0
            out = []
            for k in vgrade.LOOKS:
                g = dict(base)
                g["look"] = k
                g.pop("lut", None)
                if k and "lut_mix" not in g:
                    g["lut_mix"] = 1.0
                q = vgrade.apply_np(px, vgrade.chain(*layers[:n], g, *layers[n + 1:]), keep=False)
                out.append((k, (np.clip(q, 0, 1) * 255).astype(np.uint8).reshape(img.shape)))
            return out

        def done(res, key=key):
            from PySide6.QtGui import QIcon, QImage, QPixmap
            if key != self._looks_key:
                return                                    # (another clip picked meanwhile)
            for k, arr in res:
                h, w = arr.shape[:2]
                qi = QImage(arr.tobytes(), w, h, w * 3, QImage.Format_RGB888).copy()
                for i in range(self.looks.count()):
                    it = self.looks.item(i)
                    if it.data(Qt.UserRole) == k:
                        it.setIcon(QIcon(QPixmap.fromImage(qi)))
        if wait:
            done(work())
            return
        from .bridge import run_in_thread
        run_in_thread(work, done, lambda _msg: None)

    def _mark(self, cur: str):
        for i in range(self.looks.count()):
            it = self.looks.item(i)
            it.setSelected(it.data(Qt.UserRole) == cur)

    def _look_picked(self, it):
        ed = self.ed
        k = it.data(Qt.UserRole)
        if not ed._grade_ids():
            return
        from .. import vgrade
        ed._grade_apply({"look": k, "lut": None} if k else {"look": None},
                        f"Look: {vgrade.LOOKS.get(k, k)}" if k else "Look taken off")
        self._looks_key = None

    # ---- compare
    def _before(self):
        ids = self.ed._grade_ids()
        if ids:
            self.ed.monitor.preview_with(lambda q: q.plain_colour(ids))

    def _split(self, on: bool):
        ids = self.ed._grade_ids()
        if on and ids:
            self.ed.monitor.set_split(lambda q, ids=list(ids): q.plain_colour(ids))
        else:
            self.ed.monitor.set_split(None)

    def stop_split(self):
        if self.split_b.isChecked():
            self.split_b.setChecked(False)
        self.ed.monitor.set_split(None)

    # ---- match, copy
    def _fill_match(self):
        from PySide6.QtGui import QIcon
        ed = self.ed
        self.match_menu.clear()
        ids = set(ed._grade_ids())
        p = ed.project
        for c in self._pictures():
            if c.id in ids:
                continue
            m = p.media_of(c)
            pm = ed.thumb(m.path, c.inp) if hasattr(ed, "thumb") else None
            a = self.match_menu.addAction(QIcon(pm) if pm is not None and not pm.isNull() else QIcon(),
                                          f"{m.label} · {ve.timecode(c.start, p.fps)}")
            a.triggered.connect(lambda _c=False, cid=c.id: self.match_to(cid))
        if self.match_menu.isEmpty():
            self.match_menu.addAction("There is no other picture clip").setEnabled(False)

    def match_to(self, ref_id: str) -> dict:
        """The picked clip's colours brought to another clip's (as it looks with its own colour)."""
        import numpy as np
        from .. import vgrade, vquick
        ed = self.ed
        ids = ed._grade_ids()
        p = ed.project
        ref = p.clip(ref_id)
        if not ids or ref is None:
            return {}
        c = p.clip(ids[0])

        def pixels(cl):
            m = p.media_of(cl)
            frames = [] if m.generated else vquick.sample_frames(m.path, cl.inp, cl.dur, 6, 200, m.rotate)
            return np.concatenate([f.reshape(-1, 3) for f in frames]).astype(np.float32) / 255.0 if frames \
                else np.zeros((0, 3), np.float32)
        src, rp = pixels(c), pixels(ref)
        if len(src) < 16 or len(rp) < 16:
            ed.say("These clips can't be read", error=True)
            return {}
        target = vgrade.apply_np(rp, ref.grade, keep=False) if ref.grade else rp    # (what lies over both stays over both)
        grade = vgrade.match_grade(src, target)

        def f(q):
            q.set_grade(ids, None)
            q.set_grade(ids, grade)
        ed.apply(f, f"Colour matched to {p.media_of(ref).label} – the wheels show it")
        self._looks_key = None
        return grade

    def copy_to_all(self):
        ed = self.ed
        ids = ed._grade_ids()
        if not ids:
            return
        p = ed.project
        grade = dict(p.clip(ids[0]).grade)
        others = [c.id for c in p.clips if p.track(c.track).kind == "video" and not p.media_of(c).generated
                  and c.id not in ids]
        if not others:
            ed.say("There is no other picture clip", error=True)
            return

        def f(q):
            q.set_grade(others, None)
            if grade:
                q.set_grade(others, grade)
        ed.apply(f, f"Colour copied to {len(others)} clip{'s' if len(others) != 1 else ''}")
        self.strip._ids = []
        self.strip.refresh()


def json_key(d: dict) -> str:
    import json
    return json.dumps(d, sort_keys=True)


# ---------------------------------------------------------------- Audio
class AudioPanel(QWidget):
    """The right side of the Audio workspace: the sound tools, then the picked clip's sound."""

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="inspector")
        self.ed = editor
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 8, 8)
        v.setSpacing(6)
        v.addWidget(heading("Sound tools"))
        rows = []
        for icon, text, fn, need in (
                ("auto-fix", "Mix in one click…", lambda: editor.sound_tool("mix"), "any"),      # (30 Dec 2026)
                ("microphone-outline", "Record a voice-over…", editor.voice_over, None),
                ("music-note-off-outline", "Music down under speech…", lambda: editor.sound_tool("duck"), "any"),
                ("align-horizontal-left", "Line up clips by their sound…", lambda: editor.sound_tool("sync"),
                 "sel"),
                ("equalizer-outline", "Make clips equally loud…", lambda: editor.sound_tool("normalize"), "sel"),
                ("gauge", "Loudness of the timeline…", lambda: editor.sound_tool("loudness"), "any"),
                ("tune", "Master effects…", lambda: editor.track_effects(""), None)):
            b = tool_row(icon, text, fn)
            if need == "sel":
                ready.needs(b, editor._has_selected_clip, "Select the clips on the timeline first")
            elif need == "any":
                ready.needs(b, editor._has_clips, "Add a clip to the timeline first")
            rows.append(b)
            v.addWidget(b)
        self.tools = rows
        line = QFrame(objectName="sectionLine")
        line.setFixedHeight(1)
        v.addWidget(line)
        v.addWidget(heading("The picked clip"))
        self.hint = QLabel("Pick a clip with sound on the timeline", objectName="hint", wordWrap=True)
        v.addWidget(self.hint)
        self.holder = QVBoxLayout()                       # (the clip's sound controls come here)
        v.addLayout(self.holder)
        v.addStretch(1)

    def refresh(self):
        self.hint.setVisible(not self.ed._sound_ids())


# ---------------------------------------------------------------- Text & captions
class CaptionsPanel(QFrame):
    """Every caption as a line: a click jumps to it, a double click edits its words."""

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="libPage")
        self.ed = editor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(heading("Captions"))
        head.addStretch()
        self.srt_b = QToolButton(objectName="tight")
        self.srt_b.setIcon(theme.icon("content-save-outline"))
        self.srt_b.setToolTip("Save as .srt")
        self.srt_b.setAutoRaise(True)
        self.srt_b.clicked.connect(lambda: editor.save_srt())
        ready.needs(self.srt_b, lambda: bool(editor.project.subtitle_cues()), "No captions yet")
        head.addWidget(self.srt_b)
        lay.addLayout(head)
        self.make_b = QPushButton(theme.icon("subtitles-outline"), "Make captions from the speech")
        self.make_b.clicked.connect(self.make)
        ready.needs(self.make_b, self._has_sound, "Add a clip with speech first")
        lay.addWidget(self.make_b)
        self.find = QLineEdit(placeholderText="Find a word")
        self.find.setClearButtonEnabled(True)
        self.find.textChanged.connect(self._filter)
        lay.addWidget(self.find)
        self.list = QListWidget(objectName="libList")
        self.list.setWordWrap(True)
        self.list.setSpacing(1)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self._jump)
        self.list.itemChanged.connect(self._edited)
        lay.addWidget(self.list, 1)
        self.empty = QLabel("No captions yet. Make them from the speech, or add a title on the Captions track.",
                            objectName="hint", wordWrap=True)
        lay.addWidget(self.empty)
        self._key = None
        self._filling = False

    def _has_sound(self) -> bool:
        p = self.ed.project
        return any(p.media_of(c).has_audio or p.media_of(c).kind == "audio" for c in p.clips)

    def make(self):
        ed = self.ed
        p = ed.project
        if not any(c.id in ed.timeline.selected for c in p.clips):   # (nothing picked: the clips with sound)
            ids = {c.id for c in p.clips if p.media_of(c).has_audio or p.media_of(c).kind == "audio"}
            ed.timeline.set_selection(ids)
        ed.smart("subtitles")

    def _captions(self):
        p = self.ed.project
        tr = p.subtitles_track()
        if tr is None:
            return []
        return [c for c in p.on_track(tr.id) if p.media_of(c).kind == "title"]

    def refresh(self):
        p = self.ed.project
        caps = self._captions()
        key = [(c.id, round(c.start, 3), str(c.gen.get("text", ""))) for c in caps]
        sel = set(self.ed.timeline.selected)
        if key != self._key:
            self._key = key
            self._filling = True
            try:
                self.list.clear()
                for c in caps:
                    it = QListWidgetItem(str(c.gen.get("text", "")))
                    it.setData(Qt.UserRole, c.id)
                    it.setToolTip(ve.timecode(c.start, p.fps))
                    it.setData(Qt.UserRole + 1, ve.timecode(c.start, p.fps))
                    it.setFlags(it.flags() | Qt.ItemIsEditable)
                    it.setIcon(theme.icon("clock-outline", theme.MUTED))
                    it.setText(f"{self._short_time(c.start)}   {c.gen.get('text', '')}")
                    self.list.addItem(it)
            finally:
                self._filling = False
            self._filter(self.find.text())
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setSelected(it.data(Qt.UserRole) in sel)
        self.empty.setVisible(not caps)
        self.list.setVisible(bool(caps))

    @staticmethod
    def _short_time(t: float) -> str:
        m, s = divmod(max(0.0, t), 60)
        return f"{int(m)}:{s:04.1f}"

    def _filter(self, text: str):
        text = text.strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(bool(text) and text not in it.text().lower())

    def _jump(self, it):
        cid = it.data(Qt.UserRole)
        c = self.ed.project.clip(cid)
        if c is None:
            return
        self.ed.timeline.set_selection({cid})
        self.ed.set_playhead(c.start + min(0.1, c.dur / 2))

    def _edited(self, it):
        if self._filling:
            return
        cid = it.data(Qt.UserRole)
        c = self.ed.project.clip(cid)
        if c is None:
            return
        text = it.text()
        head = f"{self._short_time(c.start)}   "
        if text.startswith(head):
            text = text[len(head):]
        text = text.strip()
        if text and text != str(c.gen.get("text", "")):
            self.ed.apply(lambda q: q.set_gen([cid], {"text": text}), "Caption changed")


class TextPanel(QWidget):
    """The right side of Text & captions: the caption looks (for every caption at once), then the picked title."""

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="inspector")
        self.ed = editor
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 8, 8)
        v.setSpacing(6)
        v.addWidget(heading("Caption look"))
        self.looks_hint = QLabel("For every caption (or the picked ones)", objectName="hint", wordWrap=True)
        v.addWidget(self.looks_hint)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.look_b: dict[str, QToolButton] = {}
        names = {"bold": "Bold pop", "pop": "Grow", "boxed": "Boxed", "karaoke": "Karaoke", "one": "Big word",
                 "subtitle": "Clean"}
        for i, (k, (label, _look)) in enumerate(vauto.CAPTION_LOOKS.items()):
            b = QToolButton(objectName="styleCard")
            b.setText(names.get(k, k.title()))
            b.setToolTip(label)
            b.setToolButtonStyle(Qt.ToolButtonTextOnly)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.setMinimumHeight(40)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _c=False, k=k: self.use_look(k))
            ready.needs(b, lambda: bool(self._targets()), "No captions yet")
            grid.addWidget(b, i // 2, i % 2)
            self.look_b[k] = b
        v.addLayout(grid)
        # 30 Dec 2026: captions belong to the video; clear of the apps' buttons; all at once
        self.follow_c = QCheckBox("Captions follow the video")
        self.follow_c.setToolTip("Moved, cut, trimmed or sped up with it")
        self.follow_c.clicked.connect(self._follow)
        self.safe_c = QCheckBox("Keep clear of Reels and Shorts buttons")
        self.safe_c.setToolTip("On a tall video")
        self.safe_c.clicked.connect(lambda on: self._targets() and self.ed.apply(
            lambda q, ids=self._targets(): q.set_gen(ids, {"safe": 1 if on else 0}), "Captions placed"))
        self.all_b = QPushButton("Pick all captions")
        self.all_b.setToolTip("Change size, font, colour for all")
        self.all_b.clicked.connect(self._pick_all)
        for w in (self.follow_c, self.safe_c, self.all_b):
            ready.needs(w, lambda: bool(self._captions()), "No captions yet")
            v.addWidget(w)
        line = QFrame(objectName="sectionLine")
        line.setFixedHeight(1)
        v.addWidget(line)
        v.addWidget(heading("The picked title"))
        self.hint = QLabel("Pick a title or a caption on the timeline", objectName="hint", wordWrap=True)
        v.addWidget(self.hint)
        self.holder = QVBoxLayout()                       # (the title controls come here)
        v.addLayout(self.holder)
        v.addStretch(1)

    def _captions(self) -> list[str]:
        return [c.id for c in vcaptions.captions(self.ed.project)]

    def _follow(self, on: bool) -> None:
        if on:
            self.ed.apply(vcaptions.tie_all, "Captions follow the video")
        else:
            self.ed.apply(vcaptions.untie, "Captions stay where they are")
        self.refresh()

    def _pick_all(self) -> None:
        self.ed.timeline.set_selection(set(self._captions()))

    def _targets(self) -> list[str]:
        caps = self._captions()
        picked = [i for i in caps if i in self.ed.timeline.selected]
        return picked or caps

    def use_look(self, key: str):
        ids = self._targets()
        if not ids:
            return
        look = vauto._caption_look({"look": key})
        self.ed.apply(lambda q: q.set_gen(ids, look), f"Caption look: {self.look_b[key].text()}")

    def refresh(self):
        p = self.ed.project
        gen = [c for c in (p.clip(i) for i in self.ed.timeline.selected) if c is not None
               and p.media_of(c).generated]
        self.hint.setVisible(not gen)
        n, total = vcaptions.tied(p)
        self.follow_c.setChecked(bool(total) and n == total)
        ids = set(self._targets())
        self.safe_c.setChecked(bool(ids) and all(c.gen.get("safe") for c in p.clips if c.id in ids))


# ---------------------------------------------------------------- Export
CARDS = [  # key, label, sub line, icon, preset, size, quality, loudness key
    ("youtube", "YouTube", "Full HD · even loudness", "play-box-outline", "mp4_h264", None, "good", "stream"),
    ("reels", "Reels / Shorts", "Tall 1080 × 1920", "cellphone", "mp4_h264", (1080, 1920), "good", "stream"),
    ("square", "Instagram square", "1080 × 1080", "crop-square", "mp4_h264", (1080, 1080), "good", "stream"),
    ("whatsapp", "WhatsApp", "Small file · 720p", "message-outline", "mp4_h264", (1280, 720), "small", "stream"),
    ("best", "Best quality", "For keeping or editing", "star-outline", "mp4_h264", None, "high", ""),
    ("custom", "Custom", "Every setting", "tune-variant", None, None, None, None),
]
BITRATE = {"high": 16.0, "good": 8.0, "small": 2.5}       # Mb/s at 1920 × 1080 – for "about how big"


class ExportPanel(QWidget):
    """The Export workspace's right side (see the module's note). The settings are the export dialog's own."""

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="inspector")
        self.ed = editor
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 8, 8)
        v.setSpacing(8)
        v.addWidget(heading("Export for…"))
        grid = QGridLayout()
        grid.setSpacing(6)
        self.cards: dict[str, QToolButton] = {}
        for i, (key, label, sub, icon, *_rest) in enumerate(CARDS):
            b = QToolButton(objectName="styleCard")
            b.setText(f"{label}\n{sub}")
            b.setIcon(theme.icon(icon))
            b.setIconSize(QSize(20, 20))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.setMinimumHeight(48)
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _c=False, k=key: self.choose(k))
            grid.addWidget(b, i // 2, i % 2)
            self.cards[key] = b
        v.addLayout(grid)
        self.wide_hint = QLabel("", objectName="hint", wordWrap=True)
        self.reframe_b = QPushButton(theme.icon("crop-portrait"), "Auto reframe first…")
        self.reframe_b.clicked.connect(lambda: editor.smart("reframe"))
        v.addWidget(self.wide_hint)
        v.addWidget(self.reframe_b)
        self.form_box = QVBoxLayout()                     # (the export dialog's settings – Custom shows them all)
        v.addLayout(self.form_box)
        self.name = QLineEdit(placeholderText="Name")
        self.folder = QLineEdit(placeholderText="Folder")
        browse = QToolButton()
        browse.setIcon(theme.icon("folder-open-outline"))
        browse.setToolTip("Choose a folder")
        browse.clicked.connect(self._browse)
        fr = QHBoxLayout()
        fr.addWidget(self.folder, 1)
        fr.addWidget(browse)
        v.addWidget(QLabel("Name", objectName="hint"))
        v.addWidget(self.name)
        v.addWidget(QLabel("Folder", objectName="hint"))
        v.addLayout(fr)
        ql = QHBoxLayout()
        ql.addWidget(QLabel("Quality", objectName="hint"))
        self.q_slider = QSlider(Qt.Horizontal)
        self.q_slider.setRange(0, 2)
        self.q_slider.setPageStep(1)
        self.q_slider.setToolTip("Small file ← → High")
        self.q_slider.valueChanged.connect(self._quality_slid)
        self.q_name = QLabel("", objectName="hint")
        ql.addWidget(self.q_slider, 1)
        ql.addWidget(self.q_name)
        v.addLayout(ql)
        self.srt = QCheckBox("Also save the captions (.srt)")
        v.addWidget(self.srt)
        self.loud_on = QCheckBox("Even loudness (−14 LUFS)")
        self.loud_on.toggled.connect(self._loud_ticked)
        v.addWidget(self.loud_on)
        self.estimate = QLabel("", objectName="hint", wordWrap=True)
        v.addWidget(self.estimate)
        self.go = QPushButton(theme.icon("export-variant", "ON_ACCENT"), "Export the video", objectName="primary")
        self.go.setMinimumHeight(36)
        self.go.clicked.connect(self.export)
        ready.needs(self.go, editor._has_clips, "Add a clip to the timeline first")
        v.addWidget(self.go)
        v.addStretch(1)
        self.dlg = None
        self.card = "youtube"

    # the export dialog's settings, made afresh for the project as it is now
    def refresh(self):
        from .video_editor import ExportDialog
        ed = self.ed
        if self.dlg is not None:
            self.dlg.hide()
            self.dlg.setParent(None)
            self.dlg.deleteLater()
        self.dlg = ExportDialog(ed, self)
        self.dlg.setWindowFlags(Qt.Widget)
        for bb in self.dlg.findChildren(QDialogButtonBox):
            bb.hide()
        self.dlg.layout().setContentsMargins(0, 0, 0, 0)
        self.form_box.addWidget(self.dlg)
        self.dlg.quality.currentIndexChanged.connect(self._sync_quality)
        self.dlg.loud.currentIndexChanged.connect(self._sync_loud)
        for c in (self.dlg.preset, self.dlg.size, self.dlg.rate, self.dlg.range):
            c.currentIndexChanged.connect(self._estimate)
        p = ed.project
        base = os.path.splitext(os.path.basename(p.path))[0] if p.path else "My video"
        if not self.name.text().strip():
            self.name.setText(base)
        if not self.folder.text().strip():
            self.folder.setText(os.path.dirname(p.path) if p.path else (ed.s.download_dir or os.path.expanduser("~")))
        has_caps = bool(p.subtitle_cues())
        self.srt.setEnabled(has_caps)
        self.srt.setToolTip("" if has_caps else "No captions yet")
        if not has_caps:
            self.srt.setChecked(False)
        if (p.quick or {}).get("loud") is not None:
            self.card = self.card or "youtube"
        self.choose(self.card, keep_loud=(p.quick or {}).get("loud") is not None)

    def choose(self, key: str, keep_loud: bool = False):
        self.card = key
        self.cards[key].setChecked(True)
        d = self.dlg
        if d is None:
            return
        row = next(r for r in CARDS if r[0] == key)
        _k, _label, _sub, _icon, preset, size, quality, loud = row
        custom = key == "custom"
        d.setVisible(custom)
        if not custom:
            d.preset.setCurrentIndex(max(0, d.preset.findData(preset)))
            p = self.ed.project
            if size is None or tuple(size) == (p.width, p.height):
                d.size.setCurrentIndex(0)
            else:
                want = tuple(size)                    # (a tuple is not found by findData – compared by hand)
                d.size.setCurrentIndex(next((i for i in range(d.size.count()) if d.size.itemData(i) is not None
                                             and tuple(d.size.itemData(i)) == want), 0))
            d.quality.setCurrentIndex(max(0, d.quality.findData(quality)))
            if not keep_loud:
                from .. import vaudio
                d.loud.setCurrentIndex(max(0, d.loud.findData(vaudio.LOUDNESS[loud][1])))
        self._sync_quality()
        self._sync_loud()
        p = self.ed.project
        wide = p.width > p.height
        tall_card = key in ("reels", "square")
        self.wide_hint.setText("Your video is wide – it will get bars above and below. Auto reframe keeps the "
                               "person in a tall frame." if tall_card and wide else "")
        self.wide_hint.setVisible(tall_card and wide)
        self.reframe_b.setVisible(tall_card and wide)
        self._estimate()

    def _sync_quality(self):
        d = self.dlg
        i = {"small": 0, "good": 1, "high": 2}.get(d.quality.currentData(), 1)
        self.q_slider.blockSignals(True)
        self.q_slider.setValue(i)
        self.q_slider.blockSignals(False)
        self.q_name.setText(("Small", "Good", "High")[i])
        self._estimate()

    def _quality_slid(self, i: int):
        d = self.dlg
        if d is None:
            return
        d.quality.setCurrentIndex(max(0, d.quality.findData(("small", "good", "high")[i])))

    def _sync_loud(self):
        d = self.dlg
        self.loud_on.blockSignals(True)
        self.loud_on.setChecked(d.loud.currentData() is not None)
        self.loud_on.blockSignals(False)
        v = d.loud.currentData()
        self.loud_on.setText(f"Even loudness ({v:g} LUFS)".replace("-", "−") if v is not None else
                             "Even loudness (−14 LUFS)")

    def _loud_ticked(self, on: bool):
        from .. import vaudio
        d = self.dlg
        if d is None:
            return
        d.loud.setCurrentIndex(max(0, d.loud.findData(vaudio.LOUDNESS["stream" if on else ""][1])))

    def _estimate(self, *_a):
        d = self.dlg
        if d is None:
            return
        p = self.ed.project
        o = d.options()
        a, b = o["zone"] if o["zone"] else (0.0, p.duration())
        secs = max(0.0, b - a)
        w, h = o["size"] or (p.width, p.height)
        if o["preset"] in ("mp3", "wav"):
            mb = secs * (1411 if o["preset"] == "wav" else 192) / 8 / 1000
        elif o["preset"] == "mov_prores":
            mb = secs * 120 * (w * h) / (1920 * 1080) / 8
        else:
            rate = BITRATE.get(o["quality"], 8.0) * (w * h) / (1920 * 1080)
            if o["preset"] in ("mp4_h265", "webm_vp9"):
                rate *= 0.6
            mb = secs * (rate + 0.2) / 8
        m, s = divmod(int(round(secs)), 60)
        size = f"{mb / 1000:.1f} GB" if mb >= 1000 else f"{max(1, round(mb))} MB"
        ext = ve.PRESETS[o["preset"]][1]
        self.estimate.setText(f"{m}:{s:02d} · {w} × {h} · about {size} ({ext})" if o["preset"] not in
                              ("mp3", "wav") else f"{m}:{s:02d} · sound only · about {size} ({ext})")

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Export to", self.folder.text() or os.path.expanduser("~"))
        if d:
            self.folder.setText(d)

    def out_path(self) -> str:
        o = self.dlg.options()
        ext = ve.PRESETS[o["preset"]][1]
        name = (self.name.text().strip() or "My video").replace("/", "-").replace("\\", "-")
        for ch in ':*?"<>|':
            name = name.replace(ch, "-")
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
        return os.path.join(self.folder.text().strip() or os.path.expanduser("~"), name + ext)

    def export(self):
        ed = self.ed
        if not ed.project.clips or self.dlg is None:
            return
        out = self.out_path()
        folder = os.path.dirname(out)
        if not os.path.isdir(folder):
            ed.say(f"The folder isn't there: {folder}", error=True)
            return
        if os.path.exists(out):
            from PySide6.QtWidgets import QMessageBox
            if QMessageBox.question(self, "Export", f"{os.path.basename(out)} is already there. Replace it?") != \
                    QMessageBox.Yes:
                return
        if self.srt.isChecked() and self.srt.isEnabled():
            ed.save_srt(os.path.splitext(out)[0] + ".srt")
        ed.start_export(out, self.dlg.options())
