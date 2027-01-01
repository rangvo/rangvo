"""The Editor's "Quick edit choices" card (Phase 88) – every choice Quick edit made, to keep, change or take back.

Shown at the top of the project panel when the timeline came from Quick edit (Project.quick). Two kinds of choice:
  on the clips  – Colour & light, Steady (gentle / strong), Clear voice, Handheld feel (a style): switched on or off
                  at once on every clip from Quick edit (the one-click fixes' engine, udp/vfix.py), the rest of the
                  edit untouched;
  the whole video – Cut pauses and "um"s, Captions, Tall 9:16, Music under speech: they change the timing of
                  everything, so a change is made by **making the video again** from the same files with the new
                  choices (one Undo step); Music volume and Even loudness change at once.
The owner (16 Nov): "user is ticking the choices but consider that that requires fine tuning or require to reverse"."""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QSlider, QVBoxLayout)

from .. import vfix, vquick
from . import theme
from .bridge import run_in_thread, ui

CLIP_CHOICES = [("colour", "Colour & light", None), ("steady", "Steady", list(vquick.STEADY)),
                ("voice", "Clear voice", None), ("handheld", "Handheld feel", list(vquick.HANDHELD))]
WHOLE_CHOICES = [("cut", "Cut pauses and “um”s"), ("captions", "Captions"), ("tall", "Tall 9:16"),
                 ("music", "Music under speech")]


class QuickChoices(QFrame):
    def __init__(self, editor):
        super().__init__(objectName="card")
        self.ed = editor
        self._loading = False
        self._stop: threading.Event | None = None
        self.busy = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        head = QLabel("<b>Quick edit choices</b>")
        lay.addWidget(head)
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(4)
        self.ticks: dict[str, QCheckBox] = {}
        self.combos: dict[str, QComboBox] = {}
        row = 0
        for key, label, choices in CLIP_CHOICES:
            t = QCheckBox(label.replace("&", "&&"))
            t.toggled.connect(lambda on, k=key: self._clip_choice(k, on))
            g.addWidget(t, row, 0)
            self.ticks[key] = t
            if choices:
                cb = QComboBox()
                for ch in choices:
                    cb.addItem(ch)
                cb.activated.connect(lambda _i, k=key: self._clip_choice(k, True, self.combos[k].currentText()))
                g.addWidget(cb, row, 1)
                self.combos[key] = cb
            row += 1
        lay.addLayout(g)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setObjectName("sep")
        lay.addWidget(line)
        g2 = QGridLayout()
        g2.setVerticalSpacing(4)
        for k, (key, label) in enumerate(WHOLE_CHOICES):
            t = QCheckBox(label)
            t.toggled.connect(lambda _on: self._pending())
            g2.addWidget(t, k, 0, 1, 2)
            self.ticks[key] = t
        k = len(WHOLE_CHOICES)
        self.music_l = QLabel("Music volume")
        self.music_vol = QSlider(Qt.Horizontal)
        self.music_vol.setRange(-30, 6)
        self.music_vol.setToolTip("Music volume")
        self.music_vol.sliderReleased.connect(self._music_volume)
        self.music_vol.valueChanged.connect(lambda v: self.music_db.setText(f"{v:+d} dB"))
        self.music_db = QLabel("")
        self.music_db.setMinimumWidth(48)
        mrow = QHBoxLayout()
        mrow.addWidget(self.music_vol, 1)
        mrow.addWidget(self.music_db)
        g2.addWidget(self.music_l, k, 0)
        g2.addLayout(mrow, k, 1)
        self.loud = QCheckBox("Even loudness (−14 LUFS) when exported")
        self.loud.toggled.connect(self._loud)
        g2.addWidget(self.loud, k + 1, 0, 1, 2)
        lay.addLayout(g2)
        # making it again
        self.again = QFrame()
        al = QVBoxLayout(self.again)
        al.setContentsMargins(0, 4, 0, 0)
        al.setSpacing(4)
        self.again_l = QLabel("", objectName="warn", wordWrap=True)
        self.again_b = QPushButton(theme.icon("wand-sparkles"), "Make it again with these")
        self.again_b.setObjectName("primary")
        self.again_b.clicked.connect(self.make_again)
        al.addWidget(self.again_l)
        al.addWidget(self.again_b)
        self.again.hide()
        lay.addWidget(self.again)
        pr = QHBoxLayout()
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setMaximumHeight(10)
        self.prog.setTextVisible(False)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.clicked.connect(self.stop)
        pr.addWidget(self.prog, 1)
        pr.addWidget(self.stop_b)
        self.prog_row = QFrame()
        self.prog_row.setLayout(pr)
        pr.setContentsMargins(0, 0, 0, 0)
        self.prog_row.hide()
        lay.addWidget(self.prog_row)
        self._poll = QTimer(self)
        self._poll.setInterval(300)
        self._poll.timeout.connect(self.refresh)
        self.refresh()

    # ------------------------------------------------------------------ what is on
    def _quick(self) -> dict:
        return dict(self.ed.project.quick or {})

    def _clip_ids(self) -> list[str]:
        """Every clip that came from Quick edit's files (pictures and sounds; not titles, captions or music)."""
        p = self.ed.project
        files = {os.path.normcase(os.path.abspath(f)) for f in self._quick().get("files", [])}
        out = []
        for c in p.clips:
            m = p.media_of(c)
            if m.generated:
                continue
            orig = p.media.get(c.fixes.get("orig")) if c.fixes.get("orig") else m
            path = os.path.normcase(os.path.abspath((orig or m).path))
            if path in files:
                out.append(c.id)
        return out

    def _music_ids(self, p=None) -> list[str]:
        p = p if p is not None else self.ed.project
        music = (p.quick or {}).get("music") or ""
        if not music:
            return []
        want = os.path.normcase(os.path.abspath(music))
        return [c.id for c in p.clips if not p.media_of(c).generated
                and os.path.normcase(os.path.abspath(p.media_of(c).path)) == want]

    def refresh(self):
        q = self._quick()
        self.setVisible(bool(q.get("files")))                  # (30 Dec 2026: "Mix in one click" keeps its loudness there too)
        if not q.get("files"):
            return
        fixes_busy = bool(getattr(self.ed, "fixes", None) and self.ed.fixes.busy)
        working = self.busy or fixes_busy
        if working and not self._poll.isActive():
            self._poll.start()
        elif not working and self._poll.isActive():
            self._poll.stop()
        self._loading = True
        st = vfix.state(self.ed.project, self._clip_ids())
        self.ticks["colour"].setChecked(st["colour"])
        self.ticks["steady"].setChecked(bool(st["steady"]))
        self.ticks["voice"].setChecked(st["voice"])
        self.ticks["handheld"].setChecked(bool(st["handheld"]))
        if st["steady"]:
            self.combos["steady"].setCurrentText(st["steady"])
        if st["handheld"]:
            self.combos["handheld"].setCurrentText(st["handheld"])
        steps = q.get("steps", {})
        for key, _label in WHOLE_CHOICES:
            self.ticks[key].setChecked(bool(steps.get(key)))
        music = self._music_ids()
        self.music_l.setVisible(bool(music))
        self.music_vol.setVisible(bool(music))
        self.music_db.setVisible(bool(music))
        if music:
            self.music_vol.setValue(int(round(self.ed.project.clip(music[0]).gain_db)))
        self.loud.setChecked(q.get("loud") is not None)
        self._loading = False
        for k in ("colour", "voice", "handheld"):
            self.ticks[k].setEnabled(not working and (st["pictures"] if k != "voice" else st["sounds"]) > 0)
        self.ticks["steady"].setEnabled(not working and st["videos"] > 0)
        for cb in self.combos.values():
            cb.setEnabled(not working)
        for key, _l in WHOLE_CHOICES:
            self.ticks[key].setEnabled(not self.busy)
        self.prog_row.setVisible(working)
        if fixes_busy and not self.busy:
            self.prog.setValue(self.ed.fixes.prog.value())
        self._pending(refresh=False)

    # ------------------------------------------------------------------ on the clips: at once
    def _clip_choice(self, key: str, on: bool, choice: str = ""):
        if self._loading:
            return
        ids = self._clip_ids()
        if not ids:
            self.ed.say("The clips from Quick edit are no longer on the timeline", error=True)
            return
        if key in self.combos and on and not choice:
            choice = self.combos[key].currentText()
        self.ed.fixes.run(key, choice if on else "", ids=ids, off=not on)
        self.refresh()

    def _music_volume(self):
        ids = self._music_ids()
        db = float(self.music_vol.value())
        if ids:
            self.ed.apply(lambda p: p.set_gain(ids, db), f"Music at {db:+.0f} dB")

    def _loud(self, on: bool):
        if self._loading:
            return
        q = self._quick()
        q["loud"] = vquick.LOUD_TARGET if on else None

        def go(p):
            p.quick = q
        self.ed.apply(go, "Even loudness on – the export brings it to −14 LUFS" if on else
                      "Even loudness off – the export keeps the mix as it is")

    # ------------------------------------------------------------------ the whole video: made again
    def _wanted(self) -> dict:
        steps = dict(self._quick().get("steps", {}))
        for key, _l in WHOLE_CHOICES:
            if self.ticks[key].isChecked():
                steps[key] = steps.get(key) or True
            else:
                steps.pop(key, None)
        st = vfix.state(self.ed.project, self._clip_ids())     # (the clip choices as they are now)
        for key in ("colour", "voice"):
            if st[key]:
                steps[key] = True
            else:
                steps.pop(key, None)
        for key in ("steady", "handheld"):
            if st[key]:
                steps[key] = st[key]
            else:
                steps.pop(key, None)
        return steps

    def _pending(self, refresh: bool = True):
        if self._loading:
            return
        have = self._quick().get("steps", {})
        changed = [lab for key, lab in WHOLE_CHOICES if bool(have.get(key)) != self.ticks[key].isChecked()]
        self.again.setVisible(bool(changed) and not self.busy)
        if changed:
            self.again_l.setText("Changing " + ", ".join(changed).lower() + " makes the video again from your "
                                 "files – changes made here since then are replaced (Ctrl+Z brings them back).")

    def make_again(self):
        q = self._quick()
        files = [f for f in q.get("files", []) if os.path.isfile(f)]
        if not files:
            self.ed.say("Quick edit's videos aren't where they were – they can't be made again", error=True)
            return
        steps = self._wanted()
        music = q.get("music") or ""
        if steps.get("music") and not (music and os.path.isfile(music)):
            from PySide6.QtWidgets import QFileDialog
            music, _ = QFileDialog.getOpenFileName(self, "Music for under the speech", "",
                                                   "Music (*.mp3 *.m4a *.wav *.flac *.ogg *.aac *.opus)")
            if not music:
                self.ticks["music"].setChecked(False)
                return
        self.busy = True
        self._stop = stop = threading.Event()
        self.again.hide()
        self.prog.setValue(0)
        self.refresh()
        purpose = q.get("purpose") or "look"

        def say(text, frac=None):
            def go():
                if text:
                    self.ed.say(text)
                if frac is not None:
                    self.prog.setValue(int(max(0.0, min(1.0, frac)) * 100))
            ui(go)

        keep_db = float(self.music_vol.value()) if self._music_ids() else None   # (the music volume set here)

        def done(r):
            self.busy = False
            new = r["project"]

            def swap(p):
                for name in new.__dataclass_fields__:
                    if name != "path":
                        setattr(p, name, getattr(new, name))
                if keep_db is not None:
                    ids = self._music_ids(p)                     # (the new music clips, in the new project)
                    if ids:
                        p.set_gain(ids, keep_db)
            self.ed.apply(swap, "Made again: " + "; ".join(r["report"][:4]))
            if r["notes"]:
                self.ed.say(" · ".join(r["notes"]), error=True)
            self.refresh()

        def failed(msg):
            self.busy = False
            self.ed.say("Stopped – nothing was changed" if stop.is_set() else msg, error=not stop.is_set())
            self.refresh()
        run_in_thread(lambda: vquick.build(files, purpose, steps, {"music": music}, say, stop), done, failed)

    def stop(self):
        if self.busy and self._stop is not None:
            self._stop.set()
        elif getattr(self.ed, "fixes", None) and self.ed.fixes.busy:
            self.ed.fixes.stop()
