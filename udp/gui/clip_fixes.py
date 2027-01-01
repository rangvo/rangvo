"""The video editor's one-click fixes (Phase 86) – the card at the top of the clip panel.

Pick a clip on the timeline and fix it with one click: Colour & light, Steady, Clear voice, Handheld feel (these stay
on the clip – click again to take them off), Cut pauses and Tall 9:16 (done once – Ctrl+Z takes them back). Under
them the Smart tools for the clip, in sight instead of in a menu. When nothing is picked, the project panel shows
ProjectSmart: what the clip buttons are for, and the tools for the whole video.

The work is done by udp/vfix.py (the Quick edit engines) in the background; the result goes onto the timeline as one
Undo step (EditorTab.apply)."""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QProgressBar, QPushButton,
                               QSizePolicy, QToolButton, QVBoxLayout)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .. import vfix, vquick
from . import ready, theme
from .bridge import run_in_thread
from .worktime import WorkTime

# (key, icon, label, what it does) – the tooltips say it in a sentence
FIXES = [
    ("colour", "palette-outline", "Colour && light",
     "Even out the colour and light – washed-out blacks, a colour cast, too dark or too bright. Click again to "
     "take it off."),
    ("steady", "video-stabilization", "Steady",
     "Steady a shaking video (a steadied copy is made; the original file isn't changed). The arrow: Remove tremble "
     "(the fast shake, little zoom), Smooth motion or Tripod lock. Click again to take it off."),
    ("voice", "microphone-outline", "Clear voice",
     "Clean the voice: rumble, hum, noise, harsh “s” and an even level – fitted to this recording. Click again to "
     "take it off."),
    ("handheld", "vibrate", "Handheld feel",
     "A slow, natural camera sway – the arrow: Breathing, Walking or Action. Click again to take it off."),
    ("pauses", "content-cut", "Cut pauses",
     "Cut out the quiet pauses; the rest moves up. Ctrl+Z puts them back."),
    ("tall", "crop-portrait", "Tall 9:16",
     "Make the video tall (9:16, for Reels and Shorts), the frame following the speaker. Ctrl+Z puts it back."),
]
CHOICES = {"steady": list(vquick.STEADY), "handheld": list(vquick.HANDHELD)}
# the Smart tools for the picked clip (EditorTab.smart modes) – they open their window (find → look → apply)
CLIP_SMART = [
    ("fillers", "comment-remove-outline", "Remove “um”s…"),
    ("captions", "subtitles-outline", "Captions…"),
    ("novoice", "account-voice-off", "No-voice parts…"),
    ("scenes", "movie-open-outline", "Scene cuts…"),
]
# for the whole video (nothing picked: every clip)
WHOLE_SMART = [
    ("short", "crop-portrait", "Talk → Short…", "smart"),
    ("clean", "account-voice", "Clean up a talk…", "smart"),
    ("montage", "music", "Music montage…", "smart"),
    ("beats", "music", "Cut on the beat…", "smart"),
    ("duck", "music-note-off-outline", "Music + voice…", "sound"),
    ("loudness", "gauge", "Loudness…", "sound"),
]


TIPS = {"fillers": "Find “um”, “uh” … in the speech and cut them out (speech to text on this PC)",
        "captions": "Word-by-word captions from the speech, in five looks",
        "novoice": "Cut the parts where nobody speaks (voice detection)",
        "scenes": "Cut the clip where the scene changes",
        "short": "A talking video made into a Short: 9:16, pauses and “um”s cut, captions, the speaker followed",
        "clean": "A talk cleaned up: pauses and “um”s cut, the voice cleaned",
        "montage": "Your clips and pictures cut to the music's beat",
        "beats": "Cut the clips on the music's beat",
        "duck": "Turn the music down while someone speaks",
        "loudness": "Measure the video's loudness and bring it to −14 LUFS (YouTube) or another target"}


def _tile(icon: str, text: str, fn=None) -> QToolButton:
    """One button of the panel – fixes, Smart tools and the tools for the whole video all look the same (30 Dec 2026, the
    owner: they looked thrown together – boxes, boxes with a split arrow and underlined words side by side)."""
    b = QToolButton(objectName="fixButton")
    b.setIcon(theme.icon(icon))
    b.setText(text)
    b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    b.setFixedHeight(34)
    b.setMinimumWidth(60)
    b.setFocusPolicy(Qt.NoFocus)
    if fn is not None:
        b.clicked.connect(fn)
    return b


def _grid() -> QGridLayout:
    g = QGridLayout()
    g.setSpacing(6)
    g.setColumnStretch(0, 1)                                     # (two columns, the same width in every group)
    g.setColumnStretch(1, 1)
    return g


class ClipFixes(QFrame):
    """The one-click fixes for the clips picked on the timeline (the editor calls refresh() when the pick or the
    project changes)."""

    def __init__(self, editor):
        super().__init__(objectName="card")
        self.ed = editor
        self._stop: threading.Event | None = None
        self.busy = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        grid = _grid()
        self.buttons: dict[str, QToolButton] = {}
        for k, (key, icon, label, tip) in enumerate(FIXES):
            b = _tile(icon, label)
            b.setToolTip(tip)
            if key in ("colour", "steady", "voice", "handheld"):
                b.setCheckable(True)
            if key in CHOICES:
                b.setPopupMode(QToolButton.MenuButtonPopup)
                m = QMenu(b)
                for choice in CHOICES[key]:
                    m.addAction(choice, lambda _c=False, k=key, ch=choice: self.run(k, ch))
                b.setMenu(m)
            b.clicked.connect(lambda _c=False, k=key: self.run(k))
            grid.addWidget(b, k // 2, k % 2)
            self.buttons[key] = b
        lay.addLayout(grid)
        # the work in progress
        self.prog_row = QFrame()
        pl = QHBoxLayout(self.prog_row)
        pl.setContentsMargins(0, 0, 0, 0)
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setMaximumHeight(12)
        self.prog.setTextVisible(False)
        self.prog.setFixedHeight(6)
        self.stop_b = QPushButton("Stop")
        self.stop_b.setFocusPolicy(Qt.NoFocus)
        self.stop_b.clicked.connect(self.stop)
        pl.addWidget(self.prog, 1)
        pl.addWidget(self.stop_b)
        self.prog_row.hide()
        self.note = QLabel("", objectName="hint", wordWrap=True)
        self.note.setVisible(False)
        self.note.setText = self._note_text            # (shown only while it has something to say)
        lay.addWidget(self.note)
        lay.addWidget(self.prog_row)                             # (what is being done, then its bar and Stop)
        self.work = WorkTime(self, lambda t: (self.note.setText(t), self.ed.say(t)), self.prog)
        self._last: threading.Event | None = None                # (set when the work before this one has really ended)
        # the Smart tools for this clip – in sight
        lay.addSpacing(4)
        lay.addWidget(QLabel("Smart tools", objectName="sectionTitle"))
        sg = _grid()
        for k, (mode, icon, label) in enumerate(CLIP_SMART):
            sg.addWidget(_tile(icon, label, lambda _c=False, md=mode: self.ed.smart(md)), k // 2, k % 2)
        lay.addLayout(sg)
        self.refresh()

    def _note_text(self, text: str) -> None:
        QLabel.setText(self.note, text)
        self.note.setVisible(bool(text))

    # ------------------------------------------------------------------ state
    def ids(self) -> list[str]:
        p = self.ed.project
        tl = getattr(self.ed, "timeline", None)                  # (not there yet while the editor is being built)
        return [i for i in (tl.selected if tl is not None else ()) if any(c.id == i for c in p.clips)]

    def refresh(self):
        st = vfix.state(self.ed.project, self.ids())
        can = {"colour": st["pictures"], "handheld": st["pictures"], "steady": st["videos"], "tall": st["videos"],
               "voice": st["sounds"], "pauses": st["sounds"]}
        on = {"colour": st["colour"], "steady": bool(st["steady"]), "voice": st["voice"],
              "handheld": bool(st["handheld"])}
        for key, b in self.buttons.items():
            b.setEnabled(bool(can[key]) and not self.busy)
            if b.isCheckable():
                b.blockSignals(True)
                b.setChecked(bool(on.get(key)))
                b.blockSignals(False)
        label = dict((k, lab) for k, _i, lab, _t in FIXES)
        self.buttons["steady"].setText(f"Steady – {vquick.STEADY_SHORT.get(st['steady'], st['steady'].lower())}"
                                       if st["steady"] else label["steady"])
        self.buttons["handheld"].setText(f"Handheld – {st['handheld'].lower()}" if st["handheld"]
                                         else label["handheld"])
        if not self.busy:                    # (Phase 88: no standing explanation – the line is for news only)
            self.note.setText("")
        why = {"colour": "Pick a video or picture clip", "handheld": "Pick a video or picture clip",
               "steady": "Pick a video clip", "tall": "Pick a video clip",
               "voice": "Pick a clip with sound", "pauses": "Pick a clip with sound"}
        for key, b in self.buttons.items():
            b.setToolTip("" if b.isEnabled() or self.busy else f"{why[key]} first")   # (88: short; more in Help)

    # ------------------------------------------------------------------ doing it
    def run(self, key: str, choice: str = "", ids: list | None = None, off: bool | None = None) -> None:
        """A fix button: on (or a new choice) – or off when it is on and clicked plainly. ids: other clips than the
        picked ones (Phase 88: the Quick edit choices – every clip); off: True / False to force it."""
        if self.busy:
            return
        ids = list(ids) if ids is not None else self.ids()
        p = self.ed.project
        st = vfix.state(p, ids)
        on = {"colour": st["colour"], "steady": bool(st["steady"]), "voice": st["voice"],
              "handheld": bool(st["handheld"])}
        if off is False and on.get(key) and not (choice and choice != st.get(key)):
            return                                               # (already on, as asked)
        if off is True and not on.get(key):
            return                                               # (already off)
        if off is True or (off is None and on.get(key) and not (choice and choice != st.get(key))):
            off = {"colour": vfix.remove_colour, "steady": vfix.remove_steady, "voice": vfix.remove_voice,
                   "handheld": vfix.remove_handheld}[key]
            names = {"colour": "Colour & light", "steady": "Steady", "voice": "Clear voice",
                     "handheld": "Handheld feel"}
            self._apply(lambda pp: off(pp, ids), f"{names[key]} taken off")
            return
        if key == "handheld":                                    # (no reading of files: at once)
            style = choice or "Breathing"
            self._apply(lambda pp: vfix.apply_handheld(pp, ids, style),
                        f"Handheld feel ({style.lower()}) – it plays in the monitor; the zoom hides the edges")
            return
        snap = p.copy()
        stop = threading.Event()
        work = {
            "colour": (lambda say: vfix.find_colour(snap, ids, stop, say), "Looking at the colour…"),
            "steady": (lambda say: vfix.find_steady(snap, ids, choice or "Remove tremble", stop, say), "Steadying…"),
            "voice": (lambda say: vfix.find_voice(snap, ids, stop, say), "Listening to the voice…"),
            "pauses": (lambda say: vfix.find_pauses(snap, ids, stop, say), "Finding the pauses…"),
            "tall": (lambda say: vfix.find_tall(snap, ids, stop, say), "Following the speaker…"),
        }[key]
        self._start(key, work[1], stop)

        before, ended = self._last, threading.Event()
        self._last = ended

        def say(text, frac=None):
            from .bridge import ui
            ui(lambda: self._stop is stop and self._progress(text, frac))

        def do():
            try:
                if before is not None:                           # (one that was stopped is still putting its files away)
                    before.wait(15)
                return work[0](say)
            finally:
                ended.set()
        # (30 Dec 2026: after Stop nothing of this work is used – with one big clip the cuts were still made)
        run_in_thread(do, lambda res: self._stop is stop and self._found(key, res, ids),
                      lambda msg: self._stop is stop and self._failed(key, msg, stop.is_set()))

    def _apply(self, fn, done: str) -> bool:
        def safe(pp):
            try:
                return fn(pp)
            except vfix.FixError as e:
                from ..vedit import EditError
                raise EditError(str(e)) from None
        ok = self.ed.apply(safe, done)
        self.refresh()
        return ok

    def _found(self, key: str, res, ids) -> None:
        self._end()
        if key == "colour":
            self._apply(lambda pp: vfix.apply_colour(pp, res),
                        "Colour & light evened out – compare: click the button again to take it off")
        elif key == "steady":
            n_files = len(res["files"])
            if not any(res["files"].values()):
                self.ed.say("Already steady – nothing to steady here (a tripod shot is left as it is)")
                self.note.setText("This video doesn't shake – it was left as it is.")
                return
            out = {}

            def go(pp):
                out["r"] = vfix.apply_steady(pp, res, ids)
            zoom = f" – {vquick.zoom_text(res['zoom'])}" if res.get("zoom") else ""
            if self._apply(go, f"Steadied ({res['strength'].lower()}){zoom}"):
                done, still = out["r"]
                if still:
                    self.ed.say(f"Steadied ({res['strength'].lower()}) – {still} of {n_files} file(s) already "
                                "steady, left as they were")
        elif key == "voice":
            self._apply(lambda pp: vfix.apply_voice(pp, res),
                        "Clear voice: rumble, hum, noise, harsh “s” and level – fitted to this recording")
        elif key == "pauses":
            if not res["ranges"]:
                why = " (the clip is quiet almost all through – nothing was cut)" if res["skipped"] else ""
                self.ed.say("No pauses to cut" + why)
                return
            out = {}

            def cut(pp):
                out["s"] = vfix.apply_pauses(pp, res)
            if self._apply(cut, "Pauses cut"):
                n = sum(len(r) for r in res["ranges"].values())
                s = out["s"]
                long = f"{int(s // 60)} min {int(s % 60)} s" if s >= 60 else f"{s:.1f} s"
                self.ed.say(f"Cut {n} pause{'s' * (n != 1)} – {long} in all. Ctrl+Z puts them back")
        elif key == "tall":
            if self._apply(lambda pp: vfix.apply_tall(pp, res), ""):
                p = self.ed.project
                self.ed.say(f"The video is now tall ({p.width} × {p.height}), the frame following the speaker – "
                            "Ctrl+Z puts it back")

    def _failed(self, key: str, msg: str, stopped: bool = False) -> None:
        self._end()
        if stopped or msg in ("Stopped", ""):
            self.ed.say("Stopped – nothing was changed")
            self.note.setText("Stopped – nothing was changed.")
            return
        self.ed.say(msg, error=True)
        self.note.setText(msg)

    def _start(self, key: str, text: str, stop: threading.Event) -> None:
        self.busy = key
        self._stop = stop
        self.prog_row.show()
        self.work.begin(text)
        self.refresh()

    def _progress(self, text, frac) -> None:
        if self.busy:
            self.work.tell(text, frac)

    def _end(self) -> None:
        self.busy = ""
        self._stop = None
        self.work.end()
        self.prog_row.hide()
        self.refresh()

    def stop(self) -> None:
        """At once: the work ends by itself behind it, and nothing it still finds is used."""
        if self._stop is not None:
            self._stop.set()
            self._failed(self.busy, "Stopped", True)


class ProjectSmart(QFrame):
    """Nothing picked: where the one-click fixes are, and the Smart tools for the whole video."""

    def __init__(self, editor):
        super().__init__(objectName="card")
        self.ed = editor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        lay.addWidget(moved_to_help())
        lay.addWidget(QLabel("For the whole video", objectName="sectionTitle"))
        g = _grid()
        for k, (mode, icon, label, kind) in enumerate(WHOLE_SMART):
            b = _tile(icon, label, lambda _c=False, md=mode, kd=kind: self.whole(md, kd))
            ready.needs(b, lambda: bool(self.ed.project.clips), "Add a video to the timeline first")   # Phase 88
            g.addWidget(b, k // 2, k % 2)
        lay.addLayout(g)

    def whole(self, mode: str, kind: str):
        """A whole-video tool: every clip is picked for it (the tools work on the picked clips)."""
        p = self.ed.project
        if not p.clips:
            self.ed.say("The timeline is empty – add a video first (Add media…)", error=True)
            return None
        if mode not in ("duck", "loudness"):
            self.ed.timeline.set_selection({c.id for c in p.clips if not p.media_of(c).generated})
        return self.ed.smart(mode) if kind == "smart" else self.ed.sound_tool(mode)
