"""Phase 89 – the parts of the new Editor layout (the owner approved the mockups on 18 Nov 2026).

- **Dots that show what is in use** (the owner: *"like you do in your chat that you use dot … so user can able to know
  that this is currently on use"*): one colour per kind – colour, steady, speed, effects, voice, captions – on the
  timeline's clips, in "On this clip", on the workspace buttons, the library rail and the folding sections.
- **"On this clip"**: everything on the picked clip (and the sound linked to it) in one list – its dot, its name, a
  "Quick edit" mark on what Quick edit put on, an eye where it can be switched off without losing it, and ⋯ (show its
  controls / take it off).
- **Folding sections** for the clip's settings (Motion, Speed, Colour, Voice & sound, Text), **workspace buttons**
  (Edit · Colour · Audio · Text & captions · Export) and a **library rail** (Media, Transitions, Effects, Titles,
  Music) – instead of one long panel and cramped tabs.
- **Export for…**: the Export window as a workspace, with presets for where the video goes.

Nothing here edits the project itself: every change goes through the editor's own apply() (one Undo step)."""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractSpinBox, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy,
                               QSlider, QStackedWidget, QStyle, QStyleOptionSlider, QToolButton, QVBoxLayout, QWidget)

from . import theme

# ---------------------------------------------------------------- the dots
# (bright enough on the clips' dark colours and on white panels; told apart by place and name too, never by colour
# alone – each has its word in "On this clip" and a tooltip)
DOTS = {"colour": "#f59e0b", "steady": "#0ea5e9", "speed": "#8b5cf6", "effects": "#14b8a6", "voice": "#22c55e",
        "captions": "#ec4899"}
DOT_NAMES = {"colour": "Colour", "steady": "Steady", "speed": "Speed", "effects": "Motion, transition or effect",
             "voice": "Voice & sound", "captions": "Text & captions"}
# which folding section shows a kind's controls
SECTION_OF = {"colour": "colour", "steady": "motion", "speed": "speed", "effects": "motion", "voice": "sound",
              "captions": "text"}


def dot_pixmap(colour: str, size: int = 8) -> QPixmap:
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(colour))
    p.drawEllipse(0, 0, size, size)
    p.end()
    return pm


def dot_label(kind: str, size: int = 8) -> QLabel:
    lab = QLabel()
    lab.setPixmap(dot_pixmap(DOTS[kind], size))
    lab.setFixedSize(size + 2, size + 2)
    lab.setToolTip(DOT_NAMES[kind])
    return lab


# ---------------------------------------------------------------- what is on a clip
@dataclass
class Item:
    kind: str                       # a DOTS key
    name: str
    detail: str = ""
    quick: bool = False             # put on by Quick edit
    clip: str = ""                  # the clip it is on
    toggle: object = None           # callable(on: bool) – the eye; None: no eye (switching it off would lose it)
    on: bool = True
    remove: object = None           # callable() – "Take it off"
    section: str = ""               # the folding section with its controls
    extra: dict = field(default_factory=dict)


def _quick_steps(p) -> dict:
    return dict((getattr(p, "quick", None) or {}).get("steps") or {})


def clip_kinds(p, c) -> list[str]:
    """The dots of one clip (the timeline draws these) – in a fixed order."""
    out = []
    fx = c.fixes or {}
    tr = p.track(c.track)
    m = p.media.get(c.media)
    if fx.get("colour") or c.grade or (tr is not None and tr.kind == "video" and p.grade_of(c)):
        out.append("colour")
    if fx.get("steady") or fx.get("handheld"):
        out.append("steady")
    if c.retimed():
        out.append("speed")
    if (tr is not None and tr.kind == "video" and not c.plain()) or c.trans:
        out.append("effects")
    if fx.get("voice") or c.afx or abs(c.gain_db) > 0.01 or c.fade_in or c.fade_out or abs(c.pan) > 1e-3 or \
            c.channels != "stereo" or c.vol_keys:
        out.append("voice")
    if m is not None and m.generated and m.kind == "title":
        out.append("captions")
    return out


def clip_items(ed, ids) -> list[Item]:
    """Everything on the picked clips (and the clips linked to them) – for "On this clip"."""
    from .. import vaudio, vgrade
    from .. import vedit as ve
    p = ed.project
    steps = _quick_steps(p)
    group = []
    for i in p.linked(list(ids)) if ids else []:
        c = p.clip(i)
        if c is not None and c not in group:
            group.append(c)
    group.sort(key=lambda c: (p.track(c.track).kind != "video", c.start))
    items: list[Item] = []
    fixes = getattr(ed, "fixes", None)

    def fix_off(key, cid):
        return lambda: fixes.run(key, ids=[cid], off=True) if fixes is not None else None
    for c in group:
        fx = c.fixes or {}
        tr = p.track(c.track)
        m = p.media.get(c.media)
        if tr is None or m is None:
            continue
        cid = c.id
        if tr.kind == "video":
            if fx.get("colour"):
                items.append(Item("colour", "Colour & light", quick=bool(steps.get("colour")), clip=cid,
                                  remove=fix_off("colour", cid), section="colour"))
            elif c.grade:
                look = vgrade.LOOKS.get(c.grade.get("look") or "", "")
                items.append(Item("colour", "Colour", look if look and look != "None" else
                                  ("a LUT" if c.grade.get("lut") else "adjusted"), clip=cid, section="colour",
                                  remove=lambda cid=cid: ed.apply(lambda q: q.set_grade([cid], None), "Colour reset")))
            if fx.get("steady"):
                items.append(Item("steady", "Steady", str(fx.get("steady")), quick=bool(steps.get("steady")),
                                  clip=cid, remove=fix_off("steady", cid), section="motion"))
            if fx.get("handheld"):
                items.append(Item("steady", "Handheld feel", str(fx.get("handheld")),
                                  quick=bool(steps.get("handheld")), clip=cid, remove=fix_off("handheld", cid),
                                  section="motion"))
            if c.retimed():
                what = ("backwards · " if c.reverse else "") + ("a ramp" if c.ramp else f"{c.rate() * 100:g} %")
                items.append(Item("speed", "Speed", what, clip=cid, section="speed",
                                  remove=lambda cid=cid: ed.apply(lambda q: (q.set_ramp([cid], []),
                                                                             q.set_speed([cid], speed=1.0,
                                                                                         reverse=False)),
                                                                  "Speed back to normal")))
            if not c.plain():
                anim = bool(c.keys)
                items.append(Item("effects", "Motion", "animated" if anim else "moved or resized", clip=cid,
                                  section="motion",
                                  remove=lambda cid=cid: ed.apply(lambda q: q.reset_motion([cid]), "Motion reset")))
            if m.generated and m.kind == "title":
                text = str((c.gen or {}).get("text", "")).replace("\n", " ")
                items.append(Item("captions", "Caption" if tr.role == "subtitles" else "Title",
                                  text[:28] + ("…" if len(text) > 28 else ""), quick=bool(steps.get("captions")) and
                                  tr.role == "subtitles", clip=cid, section="text"))
        else:
            if fx.get("voice"):
                items.append(Item("voice", "Clear voice", quick=bool(steps.get("voice")), clip=cid,
                                  remove=fix_off("voice", cid), section="sound"))
            elif c.afx:
                for k, e in enumerate(c.afx):
                    label = vaudio.EFFECTS.get(e.get("type"), {}).get("label", e.get("type", "Effect"))

                    def tog(on, cid=cid, k=k):
                        def f(q):
                            cl = q.clip(cid)
                            chain = [dict(x) for x in cl.afx]
                            chain[k]["on"] = bool(on)
                            q.set_afx([cid], chain)
                        ed.apply(f, ("On: " if on else "Off: ") + label)

                    def rem(cid=cid, k=k):
                        def f(q):
                            cl = q.clip(cid)
                            q.set_afx([cid], [x for j, x in enumerate(cl.afx) if j != k])
                        ed.apply(f, f"Removed {label}")
                    items.append(Item("voice", label, clip=cid, toggle=tog, on=bool(e.get("on", True)), remove=rem,
                                      section="sound"))
            if abs(c.gain_db) > 0.01:
                items.append(Item("voice", "Volume", f"{c.gain_db:+.1f} dB", clip=cid, section="sound",
                                  remove=lambda cid=cid: ed.apply(lambda q: q.set_gain([cid], 0.0), "Volume reset")))
            if c.vol_keys:
                items.append(Item("voice", "Volume keyframes", str(len(c.vol_keys)), clip=cid, section="sound",
                                  remove=lambda cid=cid: ed.apply(lambda q: q.clear_vol_keys([cid]),
                                                                  "Volume keyframes removed")))
            if c.fade_in or c.fade_out:
                items.append(Item("voice", "Fades", f"in {c.fade_in:g} s · out {c.fade_out:g} s", clip=cid,
                                  section="sound",
                                  remove=lambda cid=cid: ed.apply(lambda q: q.set_fades([cid], 0.0, 0.0),
                                                                  "Fades removed")))
            if abs(c.pan) > 1e-3 or c.channels != "stereo":
                items.append(Item("voice", "Balance & channels", "", clip=cid, section="sound",
                                  remove=lambda cid=cid: ed.apply(lambda q: q.set_sound([cid], pan=0.0,
                                                                                         channels="stereo"),
                                                                  "Balance reset")))
        if c.trans:
            name = ve.TRANSITIONS.get(c.trans.get("type", ""), "Transition")
            items.append(Item("effects", "Transition in", name, clip=cid, section="transition",
                              remove=lambda cid=cid: ed.apply(lambda q: q.set_transition([cid], None),
                                                              "Transition removed")))
    return items


# ---------------------------------------------------------------- a folding section
class Section(QWidget):
    """A heading that folds its body away – the icon, the name, a dot when something in it is in use, a chevron."""
    toggled = Signal(bool)

    def __init__(self, key: str, title: str, icon: str, body: QWidget, open_: bool = False, parent=None):
        super().__init__(parent)
        self.key = key
        self.head = QToolButton(objectName="sectionHead")
        self.head.setText(title)
        self.head.setIcon(theme.icon(icon, theme.MUTED))
        self.head.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.head.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.head.setCheckable(True)
        self.head.setChecked(open_)
        self.head.setFocusPolicy(Qt.NoFocus)
        self.dot = QLabel()
        self.dot.hide()
        self.chev = QLabel()
        hl = QHBoxLayout()
        hl.setContentsMargins(0, 0, 4, 0)
        hl.setSpacing(4)
        hl.addWidget(self.head, 1)
        hl.addWidget(self.dot)
        hl.addWidget(self.chev)
        self.body = body
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.line = line = QFrame(objectName="sectionLine")
        line.setFixedHeight(1)
        lay.addLayout(hl)
        lay.addWidget(body)
        lay.addWidget(line)
        self.head.toggled.connect(self._set)
        self._set(open_)

    def _set(self, on: bool):
        self.body.setVisible(on)
        theme.icon_pixmap(self.chev, "chevron-down" if on else "chevron-right", theme.MUTED, size=16)
        self.toggled.emit(on)

    def is_open(self) -> bool:
        return self.head.isChecked()

    def bare(self, on: bool) -> None:
        """Without its heading, always open (a tab above names it) – or a heading that folds again."""
        for w in (self.head, self.chev, self.line):
            w.setVisible(not on)
        self.body.setVisible(on or self.is_open())

    def restore(self):
        """Its body back under the heading (a workspace had borrowed it)."""
        self.layout().insertWidget(1, self.body)
        self.body.setVisible(self.is_open())

    def open(self, on: bool = True):
        self.head.setChecked(on)

    def set_dot(self, kind: str | None):
        if kind:
            self.dot.setPixmap(dot_pixmap(DOTS[kind], 7))
            self.dot.setToolTip(DOT_NAMES[kind])
        self.dot.setVisible(bool(kind))


# ---------------------------------------------------------------- the workspace buttons
WORKSPACES = [("edit", "Edit", "scissors"), ("colour", "Colour", "palette-outline"),
              ("audio", "Audio", "waveform"), ("text", "Text & captions", "closed-caption-outline"),
              ("export", "Export", "export-variant")]


class WorkspaceBar(QFrame):
    """Edit · Colour · Audio · Text & captions · Export – one segmented control; a dot where the project uses it."""
    chosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent, objectName="wsBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QToolButton] = {}
        for key, label, icon in WORKSPACES:
            b = QToolButton(objectName="wsButton")
            b.setText(label.replace("&", "&&"))
            b.setIcon(theme.icon(icon))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setProperty("ws", key)
            self.group.addButton(b)
            lay.addWidget(b)
            self.buttons[key] = b
        self.buttons["edit"].setChecked(True)
        self.group.buttonClicked.connect(lambda b: self.chosen.emit(b.property("ws")))
        self._dots: dict[str, str] = {}

    def set_current(self, key: str):
        self.buttons[key].setChecked(True)

    def set_dots(self, kinds: dict[str, str | None]):
        """{workspace: dot kind or None} – the dot is drawn into the button's icon (top right)."""
        for key, label, icon in WORKSPACES:
            kind = kinds.get(key)
            if self._dots.get(key) == kind:
                continue
            self._dots[key] = kind
            b = self.buttons[key]
            if not kind:
                b.setIcon(theme.icon(icon))
                b.setToolTip("")
                continue
            base = theme.icon(icon).pixmap(QSize(18, 18), 2.0)
            pm = QPixmap(base.size())
            pm.setDevicePixelRatio(2.0)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.drawPixmap(0, 0, base)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(DOTS[kind]))
            p.drawEllipse(12, 0, 6, 6)
            p.end()
            from PySide6.QtGui import QIcon
            b.setIcon(QIcon(pm))
            b.setToolTip(f"In use in this project: {DOT_NAMES[kind].lower()}")


# ---------------------------------------------------------------- the library rail
class LibraryRail(QWidget):
    """An icon rail (Media, Transitions, Effects, Titles, Music) beside the page it shows."""
    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rail = QFrame(objectName="libRail")
        self.rail.setFixedWidth(46)
        rl = QVBoxLayout(self.rail)
        rl.setContentsMargins(5, 8, 5, 8)
        rl.setSpacing(4)
        self.rl = rl
        self.stack = QStackedWidget()
        self.group = QButtonGroup(self)
        self.buttons: dict[str, QToolButton] = {}
        self.icons: dict[str, str] = {}
        self.pages: dict[str, QWidget] = {}
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.rail)
        lay.addWidget(self.stack, 1)
        rl.addStretch()
        self.group.buttonClicked.connect(lambda b: self.show_page(b.property("lib")))

    def add(self, key: str, label: str, icon: str, page: QWidget):
        b = QToolButton(objectName="libButton")
        b.setIcon(theme.icon(icon))
        b.setIconSize(QSize(19, 19))
        b.setToolTip(label)
        b.setCheckable(True)
        b.setFocusPolicy(Qt.NoFocus)
        b.setFixedSize(36, 36)
        b.setProperty("lib", key)
        self.group.addButton(b)
        self.rl.insertWidget(self.rl.count() - 1, b)
        self.buttons[key], self.icons[key], self.pages[key] = b, icon, page
        self.stack.addWidget(page)
        if len(self.buttons) == 1:
            b.setChecked(True)

    def show_page(self, key: str):
        self.buttons[key].setChecked(True)
        self.stack.setCurrentWidget(self.pages[key])
        self.changed.emit(key)

    def current(self) -> str:
        return next((k for k, w in self.pages.items() if w is self.stack.currentWidget()), "")

    def set_dot(self, key: str, kind: str | None):
        b = self.buttons.get(key)
        if b is None:
            return
        if not kind:
            b.setIcon(theme.icon(self.icons[key]))
            return
        base = theme.icon(self.icons[key]).pixmap(QSize(19, 19), 2.0)
        pm = QPixmap(base.size())
        pm.setDevicePixelRatio(2.0)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawPixmap(0, 0, base)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(DOTS[kind]))
        p.drawEllipse(13, 0, 6, 6)
        p.end()
        from PySide6.QtGui import QIcon
        b.setIcon(QIcon(pm))


def library_page(title: str, body: QWidget, extra: QWidget | None = None) -> QWidget:
    """A library page: its name (and a button) over its list."""
    w = QFrame(objectName="libPage")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(10, 8, 10, 8)
    lay.setSpacing(6)
    head = QHBoxLayout()
    t = QLabel(title, objectName="sectionTitle")
    head.addWidget(t)
    head.addStretch()
    if extra is not None:
        head.addWidget(extra)
    lay.addLayout(head)
    lay.addWidget(body, 1)
    return w


# ---------------------------------------------------------------- "On this clip"
class OnThisClip(QFrame):
    """The list of what is on the picked clip (see the module's note)."""
    show_section = Signal(str)

    def __init__(self, editor, parent=None):
        super().__init__(parent, objectName="card")
        self.ed = editor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 6, 6)
        lay.setSpacing(0)
        head = QHBoxLayout()
        head.addWidget(QLabel("On this clip", objectName="sectionTitle"))
        head.addStretch()
        self.add_b = QToolButton(objectName="linkButton")
        self.add_b.setText("Add")
        self.add_b.setIcon(theme.icon("plus", theme.ACCENT))
        self.add_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.add_b.setPopupMode(QToolButton.InstantPopup)
        self.add_b.setToolTip("Add a fix or an effect")
        self.add_menu = QMenu(self)
        self.add_menu.aboutToShow.connect(self._fill_add)
        self.add_b.setMenu(self.add_menu)
        head.addWidget(self.add_b)
        lay.addLayout(head)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(0)
        lay.addLayout(self.rows)
        self.empty = QLabel("Nothing yet – the clip as it was recorded", objectName="hint")
        self.empty.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(self.empty)
        self.items: list[Item] = []

    def refresh(self, ids):
        self.items = clip_items(self.ed, ids)
        while self.rows.count():
            it = self.rows.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        for item in self.items:
            self.rows.addWidget(self._row(item))
        self.empty.setVisible(not self.items)

    def _row(self, item: Item) -> QWidget:
        w = QFrame(objectName="onClipRow")
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 3, 0, 3)
        hl.setSpacing(6)
        hl.addWidget(dot_label(item.kind, 8))
        name = QPushButton(objectName="onClipName")
        name.setFlat(True)
        name.setText(item.name.replace("&", "&&") + (f"  · {item.detail}" if item.detail else ""))
        name.setToolTip(f"Show the {DOT_NAMES[item.kind].lower()} settings")
        name.setCursor(Qt.PointingHandCursor)
        name.clicked.connect(lambda _c=False, s=item.section: self.show_section.emit(s))
        if not item.on:
            name.setProperty("off", True)
        hl.addWidget(name, 1)
        if item.quick:
            hl.addWidget(QLabel("Quick edit", objectName="badge"))
        if item.toggle is not None:
            eye = QToolButton(objectName="tight")
            eye.setIcon(theme.icon("eye-outline" if item.on else "eye-off-outline", theme.MUTED))
            eye.setToolTip("Switch off" if item.on else "Switch on")
            eye.setAutoRaise(True)
            eye.clicked.connect(lambda _c=False, it=item: it.toggle(not it.on))
            hl.addWidget(eye)
        more = QToolButton(objectName="more")
        more.setIcon(theme.icon("dots-horizontal", theme.MUTED))
        more.setToolTip("More")
        more.setAutoRaise(True)
        more.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(more)
        m.addAction(theme.icon("tune-variant"), "Show its settings", lambda s=item.section: self.show_section.emit(s))
        if item.remove is not None:
            m.addAction(theme.icon("close"), "Take it off", item.remove)
        more.setMenu(m)
        hl.addWidget(more)
        return w

    def _fill_add(self):
        """Fixes and sound effects for the picked clip (the same as the Effects library)."""
        m = self.add_menu
        m.clear()
        ed = self.ed
        fixes = getattr(ed, "fixes", None)
        if fixes is not None:
            from .clip_fixes import FIXES
            for key, icon, label, _tip in FIXES:
                if key in ("pauses", "tall"):
                    continue
                a = m.addAction(theme.icon(icon), label.replace("&&", "&"), lambda k=key: fixes.run(k))
                a.setEnabled(fixes.buttons[key].isEnabled() if key in getattr(fixes, "buttons", {}) else True)
        m.addSeparator()
        sm = m.addMenu(theme.icon("tune-vertical"), "Sound effect")
        from .. import vaudio
        for k, spec in vaudio.EFFECTS.items():
            sm.addAction(theme.icon(spec.get("icon", "tune")), spec["label"], lambda k=k: ed.add_sound_effect(k))
        m.addSeparator()
        tm = m.addMenu(theme.icon("transition"), "Transition in")
        from .. import vedit as ve
        for k, label in ve.TRANSITIONS.items():
            tm.addAction(label, lambda k=k: ed.transition_here(k))


# ---------------------------------------------------------------- the clips in a strip (the Colour workspace)
class MidSlider(QSlider):
    """A slider whose line is filled from where it starts (0 in the middle) to where it stands – how much was changed, and
    to which side, is seen at once."""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.start = 0

    def paintEvent(self, _e):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        st = self.style()

        def at(v: int) -> float:
            opt.sliderPosition = v
            return st.subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self).center().x() + 0.5

        a, b = at(self.start), at(self.sliderPosition())           # (`opt` is left at the real place)
        q = QPainter(self)
        q.setRenderHint(QPainter.Antialiasing)
        q.setPen(Qt.NoPen)
        y = self.height() / 2 - 2
        q.setBrush(QColor(theme.BORDER))
        q.drawRoundedRect(QRectF(2, y, self.width() - 4, 4), 2, 2)
        q.setBrush(QColor(theme.ACCENT if self.isEnabled() else theme.MUTED))
        q.drawRoundedRect(QRectF(min(a, b), y, abs(b - a), 4), 2, 2)
        opt.subControls = QStyle.SC_SliderHandle
        st.drawComplexControl(QStyle.CC_Slider, opt, q, self)
        q.end()


class SlideRow(QWidget):
    """A number as a slider: its name, the slider, the number itself (type it). Double-click the name or the slider: back
    to how it was (30 Dec 2026 – there were only number fields). The mouse wheel scrolls the panel, it changes nothing."""

    def __init__(self, label: str, spin, start: float, parent=None):
        super().__init__(parent)
        self.spin, self.start = spin, start
        self.k = 100 if spin.decimals() else 1
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.name = QLabel(label)
        self.name.setMinimumWidth(78)
        self.slider = MidSlider()
        self.slider.start = round(start * self.k)
        self.slider.setRange(round(spin.minimum() * self.k), round(spin.maximum() * self.k))
        self.slider.setPageStep(round(spin.singleStep() * self.k))
        self.slider.setSingleStep(self.slider.pageStep())
        self.slider.setMinimumWidth(60)
        self.slider.setToolTip(label)
        spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        spin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        spin.setObjectName("slideNumber")
        spin.setFixedSize(58, 26)
        for w, stretch in ((self.name, 0), (self.slider, 1), (spin, 0)):
            lay.addWidget(w, stretch)
            w.installEventFilter(self)
        self.show_value()
        self.slider.valueChanged.connect(lambda v: spin.setValue(v / self.k))
        spin.valueChanged.connect(lambda _v: self.show_value())

    def show_value(self) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(round(self.spin.value() * self.k))
        self.slider.blockSignals(False)

    def eventFilter(self, w, e):
        if e.type() == QEvent.Wheel and not (w is self.spin and w.hasFocus()):
            e.ignore()
            return True
        if e.type() == QEvent.MouseButtonDblClick and w is not self.spin:
            self.spin.setValue(self.start)
            return True
        return super().eventFilter(w, e)


class ClipStrip(QWidget):
    """The picture clips of the timeline as a row of pictures – a click picks one (the Colour workspace)."""

    def __init__(self, editor, parent=None, vertical: bool = False):
        super().__init__(parent)
        self.ed = editor
        self.row = QVBoxLayout(self) if vertical else QHBoxLayout(self)
        if vertical:
            self.row.setAlignment(Qt.AlignHCenter)
        self.row.setContentsMargins(2, 2, 2, 2)
        self.row.setSpacing(8)
        self._ids: list = []
        self.tail = QHBoxLayout()
        self.tail.setSpacing(6)

    def refresh(self):
        from .. import vedit as ve
        p = self.ed.project
        clips = sorted([c for c in p.clips if p.track(c.track).kind == "video" and not p.media_of(c).generated],
                       key=lambda c: (c.start, c.track))
        sel = set(self.ed.timeline.selected)
        ids = self.ed._grade_ids() if getattr(self.ed, "colour_scope", "clip") == "group" else []
        group = set(p.colour_group(ids[0])) if ids else set()      # (a tick: this clip is in the group)
        key = [(c.id, c.id in sel, "colour" in clip_kinds(p, c), c.id in group) for c in clips]
        if key == self._ids:
            return
        self._ids = key
        while self.row.count():
            it = self.row.takeAt(0)
            if it.widget() is not None:
                it.widget().hide()
                it.widget().deleteLater()
        for c in clips[:40]:
            m = p.media_of(c)
            b = QToolButton(objectName="stripClip")
            pm = self.ed.thumb(m.path, c.inp)
            if pm is not None and not pm.isNull():
                pm = pm.scaled(96, 54, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                if "colour" in clip_kinds(p, c):
                    q = QPainter(pm)
                    q.setRenderHint(QPainter.Antialiasing)
                    q.setPen(QColor(255, 255, 255))
                    q.setBrush(QColor(DOTS["colour"]))
                    q.drawEllipse(5, 5, 9, 9)
                    q.end()
                if c.id in group:
                    q = QPainter(pm)
                    q.setRenderHint(QPainter.Antialiasing)
                    q.setPen(Qt.NoPen)
                    q.setBrush(QColor(255, 255, 255))
                    q.drawEllipse(76, 4, 16, 16)
                    q.setPen(QPen(QColor(20, 20, 20), 2))
                    q.drawPolyline([QPointF(80, 12), QPointF(83, 15), QPointF(88, 9)])
                    q.end()
                from PySide6.QtGui import QIcon
                b.setIcon(QIcon(pm))
                b.setIconSize(QSize(96, 54))
            b.setToolTip(f"{m.label} · {ve.timecode(c.start, p.fps)}")
            if pm is None or pm.isNull():
                b.setText(m.label)
            b.setCheckable(True)
            b.setChecked(c.id in sel)
            b.clicked.connect(lambda _c=False, cid=c.id: self._pick(cid))
            self.row.addWidget(b)
        self.row.addStretch()

    def lie(self, on: bool) -> None:
        """The clips side by side (under the picture) or one above the other (beside it)."""
        self.row.setDirection(QHBoxLayout.LeftToRight if on else QVBoxLayout.TopToBottom)
        self.row.setAlignment(Qt.AlignVCenter if on else Qt.AlignHCenter)

    def _pick(self, cid: str):
        ed = self.ed
        ids = ed._grade_ids() if getattr(ed, "colour_scope", "clip") == "group" else []
        if ids and cid not in ids:                             # (Group: a click adds a clip or takes it out)
            ed.apply(lambda q: q.toggle_in_group(ids[0], cid), "Group changed")
            self._ids = []
            self.refresh()
            return
        ed._pick_group(cid)
        c = ed.project.clip(cid)
        if c is not None:
            ed.set_playhead(c.start + min(c.dur * 0.3, 1.0))
        self._ids = []
        self.refresh()
