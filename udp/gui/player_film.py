"""Phase 145b: what the Player does with the film that is on, beside playing it (a part of PlayerPage, kept in a file of its own):
its tracks and delays remembered, the second subtitle, the lines that are said (and made from the speech), "What did they say?",
the next episode, the sleep timer, "Continue watching"."""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QWidget
from shiboken6 import isValid

from .. import episodes, iptv_more, lyrics, paths, spoken, vsubs
from ..utils import CATEGORIES
from . import theme
from .bridge import run_in_thread, ui
from .lines_panel import LinesPanel
from .player_home import PlayerHome
from .seek_bar import clock

log = logging.getLogger(__name__)
BACK = 10.0                  # "What did they say?": seconds back
WAIT = 8                     # seconds before the next episode starts
FADE = 10.0                  # the sound goes down before the sleep timer stops the film
SLEEP = (15, 30, 45, 60, 90, 120)


def _is(path: str, kind: str) -> bool:
    return "://" not in path and os.path.splitext(path)[1].lower() in CATEGORIES[kind]


def _same(a: str, b: str) -> bool:
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class FilmParts:
    """(Mixed into PlayerPage: `self` is the page.)"""

    def _make_film_parts(self) -> None:
        self._film_ready = False                         # the tracks of this film are known and chosen
        self._choice: dict = {}                          # what was remembered for it
        self._tracks_were: dict = {}
        self._pass_on: dict = {}                         # the last episode's choice, for the next one
        self._said: tuple | None = None                  # (start, until, the subtitle before, the one shown)
        self._next_path, self._next_left = "", 0
        self._sleep: float | str = 0.0                   # 0 = off, else when (monotonic), or "end"
        self._sleep_low = False
        self._speech = None                              # the SpeechLines at work
        self._lines_of: tuple = ()                       # (film, track) the panel shows
        self._extracting: tuple = ()
        self._find_later = False
        self._item = None                                # a film, an episode or an archive programme of the TV provider
        self._last_item = None
        self._next_item = None
        self._live_now: tuple | None = None              # live TV: the part that is kept (from, to)
        self._live_lag = 0.0                             # how far behind the newest second "now" is

    # ================================================================ widgets
    def _make_home(self) -> PlayerHome:
        h = PlayerHome(self.memory)
        h.chosen.connect(self._home_chosen)
        h.removed.connect(self._home_forget)
        h.open_files.connect(self._open_files)
        h.resized.connect(lambda s: self.engine.widget.resize(s))       # (the player's window has its size before it is seen)
        return h

    def _home_chosen(self, src: str) -> None:
        if not src.startswith("rangvo-tv://"):
            self.add([src])
            return
        name = next((e["name"] for e in self.memory.recent(500) if e["src"] == src), "")
        ch = self.tv.by_memory(src, name)
        if ch is None:
            self.osd("This TV source was removed")
            self.now.setText("This TV source was removed.")
        else:
            self.play_tv_film(ch)

    def _home_forget(self, src: str) -> None:
        self.memory.forget(src)
        self.memory.save()
        self.home.look()

    def _show_stage(self) -> None:
        """The film – or, while there is none, "Continue watching"."""
        film = bool(self.current) or bool(self.cast.cast)
        w = self.engine.widget if film else self.home
        if self.stage.currentWidget() is not w:
            self.stage.setCurrentWidget(w)
            if film and hasattr(self.engine, "repaint_surface"):
                QTimer.singleShot(0, self.engine.repaint_surface)
        if not film and self.isVisible():
            self.home.look()

    def _make_lines(self) -> LinesPanel:
        self.lines = LinesPanel()
        self.lines.go.connect(self._seek_abs)
        self.lines.make.connect(self._speech_start)
        self.lines.stop_making.connect(self._speech_stop)
        self.lines.wanted.connect(lambda: self._load_lines(True))
        return self.lines

    def _make_next_row(self) -> QWidget:
        self.next_row = QWidget()
        lay = QHBoxLayout(self.next_row)
        lay.setContentsMargins(0, 0, 0, 0)
        self.next_l = QLabel("", objectName="hint")
        self.next_now_b = QPushButton(theme.icon("skip-next"), "Play now")
        self.next_now_b.clicked.connect(self._next_go)
        self.next_no_b = QPushButton(theme.icon("close"), "Cancel")
        self.next_no_b.clicked.connect(self._next_cancel)
        for w in (self.next_l, self.next_now_b, self.next_no_b):
            lay.addWidget(w)
        lay.addStretch()
        self.next_row.hide()
        self._next_timer = QTimer(self, interval=1000)
        self._next_timer.timeout.connect(self._next_tick)
        return self.next_row

    # ================================================================ a new film
    def _new_film(self, options: dict | None = None, remembered: bool = True) -> dict:
        """Before anything is loaded: nothing of the film before stays (its delays did, until now)."""
        self._said = None
        self._next_cancel(quiet=True)
        self._film_ready, self._lines_of, self._extracting, self._find_later = False, (), (), False
        self._speech_stop(quiet=True)
        self.lines.show_lines([])
        self._live_now, self._live_lag = None, 0.0
        self._choice = self.memory.tracks(self._memkey()) if remembered else {}
        if not self._choice and remembered and self._pass_on:
            self._choice = {k: v for k, v in self._pass_on.items() if k in ("al", "sl", "s2l", "soff")}
        self._pass_on = {}
        self._tracks_were = {}
        self.audio_delay.setValue(float(self._choice.get("ad") or 0.0))
        self.sub_delay.setValue(float(self._choice.get("sd") or 0.0))
        if not self.engine.full:
            return dict(options or {})
        return {"aid": "auto", "sid": "auto", "secondary-sid": "no", **(options or {})}

    def _poll_film(self, st: dict) -> None:
        """(Four times a second.)"""
        if self.current and not self._film_ready and not self.cast.cast and self.engine.full and self.engine.film_there():
            self._film_ready = True
            if self._remembered():
                self._apply_choice()
            self._refresh_tracks()
            self._tracks_were = self._tracks_now()
            self._load_lines()
        if self._said is not None:
            self._said_poll(st)
        self.lines.delay = 0.0 if self._lines_are_song() else self.sub_delay.value()
        if self.current:
            self.lines.follow(st["pos"])
        self._sleep_poll(st)
        self._show_stage()

    # ================================================================ tracks remembered
    def _tracks_now(self) -> dict:
        """The choice as it is: tracks by number and language, outside files by their path."""
        if self._said is not None or not self._film_ready:
            return self._tracks_were
        tr = {(t.get("type"), t.get("id")): t for t in self.engine.tracks()}
        out = {}
        for key, kind, tid in (("a", "audio", self.engine.track_id("audio")), ("s", "sub", self.engine.track_id("sub")),
                               ("s2", "sub", self.engine.track_id("sub2"))):
            t = tr.get((kind, tid))
            if t is None:
                out[key + "off"] = True
                continue
            if t.get("external-filename") and not str(t["external-filename"]).startswith(("http://", "https://")):
                out[key + "f"] = str(t["external-filename"])
            else:
                out[key] = tid
            if t.get("lang"):
                out[key + "l"] = str(t["lang"])
        out["ad"], out["sd"] = round(self.audio_delay.value(), 2), round(self.sub_delay.value(), 2)
        return out

    def _keep_tracks(self) -> None:
        """Remember them, once they are not what they were when the film began."""
        if not self.engine.full or not self._film_ready or self._said is not None or not self._remembered():
            return
        now = self._tracks_now()
        if now != self._tracks_were:
            self._tracks_were = now
            self.memory.set_tracks(self._memkey(), now)

    def _apply_choice(self) -> None:
        c = self._choice
        if not c:
            return
        e = self.engine
        for key, kind, prop in (("a", "audio", "audio"), ("s", "sub", "sub"), ("s2", "sub", "sub2")):
            tracks = [t for t in e.tracks() if t.get("type") == kind]
            tid = None
            if c.get(key + "off"):
                if key != "a" or tracks:
                    e.set_track(prop, None)
                continue
            if c.get(key + "f"):
                f = c[key + "f"]
                hit = next((t for t in tracks if _same(str(t.get("external-filename") or ""), f)), None)
                if hit is None and os.path.isfile(f):
                    e.load_subtitle(f)
                    hit = next((t for t in e.tracks() if _same(str(t.get("external-filename") or ""), f)), None)
                tid = hit.get("id") if hit else None
            elif c.get(key) is not None:
                tid = next((t["id"] for t in tracks if t.get("id") == c[key]), None)
            elif c.get(key + "l"):                                    # (the next episode: the same language)
                tid = next((t["id"] for t in tracks if t.get("lang") == c[key + "l"]), None)
            if tid is not None:
                e.set_track(prop, tid)

    # ================================================================ the lines that are said
    def _lines_are_song(self) -> bool:
        return bool(self._lines_of) and self._lines_of[1] == "song"

    def _load_lines(self, now: bool = False) -> None:
        """What the panel shows: a song's words, or the lines of the subtitle that is on (of the first text one while they
        are off). Tracks inside a film mean reading the whole file: only when somebody looks at the panel or searches."""
        path = self._current_file()
        if not self._film_ready or self._speech is not None:
            self._find_later = self._find_later or now
            return
        if not path:
            if self.current:
                self.lines.show_lines([], "Only for files on this PC." if self.tv.playing_channel() is None else "")
            return
        if _is(path, "Music"):
            return self._load_song(path)
        t = self._text_track()
        key = (path, "" if t is None else str(t.get("external-filename") or f"#{t.get('id')}"))
        if t is None:
            if self._lines_of != key:
                self._lines_of = key
                self.lines.show_lines([], "This film has no subtitles that can be searched. They can be made from the speech; "
                                          "nothing leaves this PC.")
            return
        if self._lines_of == key or self._extracting == key:
            return
        inside = not t.get("external-filename")
        if inside and not now and not self.lines.isVisible():
            return
        n = sum(1 for x in self.engine.tracks() if x.get("type") == "sub" and not x.get("external")
                and x.get("id", 0) < t.get("id", 0))
        self._extracting = key
        self.lines.show_lines([], "Reading the subtitles…")

        def read():
            if not inside:
                return spoken.cues_of(str(t["external-filename"]))
            d = tempfile.mkdtemp(prefix="udp_lines_")
            try:
                return spoken.cues_of(vsubs.extract_track(path, {"index": n, "codec": t.get("codec")}, d))
            finally:
                shutil.rmtree(d, ignore_errors=True)

        def there(cues, words=""):
            if self._extracting != key or not isValid(self.lines):
                return
            self._extracting, self._lines_of = (), key
            self.lines.show_lines(cues, words or ("" if cues else "There are no lines in this subtitle."))
        run_in_thread(read, there, lambda e: there([], f"The subtitles couldn't be read: {e}"))

    def _load_song(self, path: str) -> None:
        if self._lines_of == (path, "song"):
            return
        self._lines_of = (path, "song")
        meta = self.engine.metadata()
        tag = next((str(v) for k, v in meta.items() if str(k).lower().startswith(("lyrics", "unsyncedlyrics"))), "")

        def there(got):
            if self._lines_of != (path, "song") or not isValid(self.lines):
                return
            cues, words = got
            if words:
                self.lines.show_words(words, "Lyrics (without times)")
            else:
                self.lines.show_lines(cues, "Lyrics" if cues else "No lyrics: put a file with the song's name and .lrc beside it.")
            subs = [str(t.get("external-filename") or "") for t in self.engine.tracks() if t.get("type") == "sub"]
            if cues and all(f.lower().endswith(".lrc") for f in subs):        # (mpv shows the times inside a line too)
                self._song_on_screen(cues)
        run_in_thread(lambda: lyrics.of(path, tag), there, None)

    def _song_on_screen(self, cues: list) -> None:
        from .. import vsmart
        f = paths.data_dir() / "lyrics.srt"
        try:
            f.write_text(vsmart.srt(cues), encoding="utf-8")
            self.engine.add_subtitle(str(f))
            self._tracks_were = self._tracks_now()                    # (made by us: not a choice to remember)
        except Exception:  # noqa: BLE001 – (they are in the panel anyway)
            log.debug("lyrics on the picture", exc_info=True)

    def _text_track(self) -> dict | None:
        """The subtitle that is on, if it is text; else the first text one (your language first)."""
        subs = [t for t in self.engine.tracks() if t.get("type") == "sub" and t.get("codec") not in vsubs.PICTURE_CODECS]
        on = self.engine.track_id("sub")
        want = [x.strip().lower()[:2] for x in (self.s.player_sub_lang or "").split(",") if x.strip()]
        return next((t for t in subs if t.get("id") == on), None) or \
            next((t for t in subs if str(t.get("lang") or "").lower()[:2] in want), None) or (subs[0] if subs else None)

    def find_said(self) -> None:
        """Ctrl+F: the search line, with the panel it is in."""
        if self.fullscreen or self.minimal or self.pip:
            self._leave_views()
        if not self.panel_b.isChecked():
            self._panel_key()
        self.side.setCurrentWidget(self.tracks_tab)
        self._load_lines(True)
        self.tracks_tab.ensureWidgetVisible(self.lines)
        self.lines.search.setFocus()
        self.lines.search.selectAll()

    # ---------------------------------------------------------------- from the speech
    def _speech_start(self, model: str, english: bool) -> None:
        path = self._current_file()
        if not path or self._speech is not None:
            self.osd("Open a film from this PC first" if not path else "Already listening to this film")
            return
        if not self.engine.full or not self._dur:
            self.osd("This needs the full player engine")
            return
        out = spoken.speech_file(path, english)
        whole = not self.memory.flag(path, "half" + ("_en" if english else ""))
        if os.path.exists(out) and whole:
            b = QMessageBox(QMessageBox.Question, "Subtitles from the speech",
                            f"“{os.path.basename(out)}” is there already.", parent=self)
            use = b.addButton("Use it", QMessageBox.AcceptRole)
            again = b.addButton("Make it again (the old one is kept)", QMessageBox.DestructiveRole)
            b.addButton(QMessageBox.Cancel)
            b.exec()
            if b.clickedButton() is use:
                return self._add_sub_file(out)
            if b.clickedButton() is not again:
                return
            old, n = out[:-4] + ".old.srt", 2
            while os.path.exists(old):
                old, n = f"{out[:-4]}.old {n}.srt", n + 1
            try:
                os.replace(out, old)
            except OSError as e:
                self.lines.say(f"The old file couldn't be kept: {e}")
                return
        name = "half" + ("_en" if english else "")
        self.memory.set_flag(path, name, True)
        self.memory.save()
        job = spoken.SpeechLines(path, out, self._dur, self._pos(), model, "", english,
                                 lambda what, x: ui(lambda: self._speech_told(job, path, name, what, x)))
        self._speech = job
        self.lines.working(True)
        self.lines.show_lines([], "Listening to the film – the first lines come in a moment…")
        job.start()

    def _speech_stop(self, quiet: bool = False) -> None:
        job = self._speech
        if job is None:
            return
        job.cancel()
        self._speech = None
        self.lines.working(False)
        if not quiet:
            self.lines.say("Stopped. The lines up to here are kept beside the film.")

    def _speech_told(self, job, path: str, name: str, what: str, x) -> None:
        if not isValid(self.lines):
            return
        if what == "done":                                       # (also when another film is on by now)
            self.memory.set_flag(path, name, False)
            self.memory.save()
        if job is not self._speech or not _same(path, self.current):
            return
        if what == "getting":
            self.lines.say(f"Getting the speech engine's voice model, once… {round(100 * x)} %")
        elif what == "lines":
            self._lines_of = (path, job.out)
            self.lines.show_lines(x, f"Listening… {clock(job.heard)} of {clock(job.dur)}")
            if x:
                self.engine.fresh_subtitle(job.out)
                self._refresh_tracks()
        else:
            self._speech = None
            self.lines.working(False)
            if what == "done":
                self.lines.say(f"Finished: {os.path.basename(job.out)}")
                self._keep_tracks()
            elif what == "failed":
                self.lines.say(str(x))

    # ================================================================ "What did they say?"
    def what_said(self) -> None:
        """W: ten seconds back, and subtitles just for that part."""
        if not self.current or self.cast.cast or self.tv.playing_channel() is not None:
            self.osd("Play a film first" if not self.current else "Only for films and videos")
            return
        pos = self._pos()
        if self._said is not None:                               # (once more: another ten seconds back)
            start, until, was, shown = self._said
            self._said = (max(0.0, min(start, pos) - BACK), until, was, shown)
        else:
            was = self.engine.track_id("sub") if self.engine.full else 0
            t = None if was else (self._text_track() if self.engine.full else None)
            if was or t is None:
                self._seek_abs(max(0.0, pos - BACK))
                self.engine.play()
                self.osd("Once more" if was else "Once more (this film has no subtitles – Tracks: Subtitles from the speech)")
                return
            self._said = (max(0.0, pos - BACK), pos, was, t.get("id"))
            self.engine.set_track("sub", t.get("id"))
        self._seek_abs(self._said[0])
        self.engine.play()
        self.osd("What did they say?")

    def _said_poll(self, st: dict) -> None:
        start, until, was, shown = self._said
        if self.engine.track_id("sub") != shown:                 # (you chose another one meanwhile: that stays)
            self._said = None
        elif st["pos"] > until + 0.5 or st["pos"] < start - 3:
            self.engine.set_track("sub", was or None)
            self._said = None
            self._refresh_tracks()

    # ================================================================ the next episode
    def _film_ended(self) -> None:
        """At the end: the playlist goes on – or, at its end, the next episode of this series."""
        if self._sleep == "end":
            self._sleep_off()
            self.osd("The film is over – good night")
            return
        if self._item is not None:
            nxt = self.tv.next_episode(self._item) if self._item.kind == "episode" else None
            if nxt is not None and getattr(self.s, "player_next_episode", True):
                self._next_offer(nxt.name, nxt)
            return
        path = self._current_file()
        n = self.playlist.count()
        more = self.loop.currentData() == "all" or (self.shuffle.isChecked() and n > 1) or \
            -1 < self._current_row() < n - 1 or self._after_removed is not None
        if more or not path or not getattr(self.s, "player_next_episode", True) or not _is(path, "Video"):
            self._step(1)
            return

        def there(nxt):
            if nxt and _same(path, self.current) and self._ended_handled:
                self._next_offer(nxt)
        run_in_thread(lambda: episodes.next_of(path, CATEGORIES["Video"]), there, None)

    def _next_offer(self, path: str, item=None) -> None:
        self._next_path, self._next_left, self._next_item = path, WAIT, item
        self._next_say()
        self.resume_row.hide()
        self.next_row.show()
        self._next_timer.start()

    def _next_say(self) -> None:
        name = os.path.basename(self._next_path)
        self.next_l.setText(f"Next episode in {self._next_left} s: {name}")
        if self.fullscreen or self.minimal:
            self.osd(f"Next episode in {self._next_left} s: {name}\nN = now, Esc = no")

    def _next_tick(self) -> None:
        if not self._next_path or not self._ended_handled:
            return self._next_cancel(quiet=True)
        self._next_left -= 1
        if self._next_left <= 0:
            self._next_go()
        else:
            self._next_say()

    def _next_go(self) -> None:
        path, item = self._next_path, self._next_item
        if path:
            self._pass_on = self._tracks_now()
            self._next_cancel(quiet=True)
            self.play_tv_film(item) if item is not None else self.add([path])

    def _next_cancel(self, quiet: bool = False) -> bool:
        """True when there was something to cancel."""
        was, self._next_path, self._next_item = bool(self._next_path), "", None
        self._next_timer.stop()
        self.next_row.hide()
        if was and quiet is not True:
            self.osd("The next episode doesn't start")
        return was

    # ================================================================ sleep timer
    def _sleep_menu(self, m) -> None:
        """(Into the "More" menu.)"""
        sm = m.addMenu(theme.icon("sleep"), "Sleep timer")
        acts = [(0, sm.addAction("Off", self._sleep_off))]
        acts += [(n, sm.addAction(f"In {n} minutes", lambda n=n: self.sleep_in(n))) for n in SLEEP]
        acts.append(("end", sm.addAction("At the end of this film", lambda: self.sleep_in("end"))))
        for _n, a in acts:
            a.setCheckable(True)

        def sync():
            left = 0 if not self._sleep or self._sleep == "end" else max(0.0, self._sleep - time.monotonic())
            sm.setTitle(f"Sleep timer ({max(1, round(left / 60))} min)" if left else
                        "Sleep timer (end of the film)" if self._sleep == "end" else "Sleep timer")
            for n, a in acts:
                a.setChecked(n == ("end" if self._sleep == "end" else 0 if not self._sleep else -1))
        m.aboutToShow.connect(sync)

    def sleep_in(self, minutes) -> None:
        self._sleep_off()
        self._sleep = "end" if minutes == "end" else time.monotonic() + float(minutes) * 60
        self.osd("The Player stops at the end of this film" if minutes == "end" else f"The Player stops in {minutes:g} minutes")

    def _sleep_off(self) -> None:
        self._sleep = 0.0
        if self._sleep_low:
            self._sleep_low = False
            self.engine.set_volume(self.vol.value())

    def _sleep_poll(self, st: dict) -> None:
        if not self._sleep or self._sleep == "end":
            return
        left = self._sleep - time.monotonic()
        if left > FADE:
            return
        if left > 0:
            if not self.cast.cast and not st["paused"]:
                if not self._sleep_low:
                    self.osd("Good night – the Player stops now (More → Sleep timer → Off: go on)")
                self._sleep_low = True
                self.engine.set_volume(round(self.vol.value() * left / FADE))
            return
        self._sleep = 0.0
        self._next_cancel(quiet=True)
        if self.recording:                                       # (a recording goes on: only the sound is off)
            self.engine.set_mute(True)
        elif self.cast.cast:
            self.toggle() if not st["paused"] else None
        elif self.tv.playing_channel() is not None:
            self.stop()
        else:
            self.engine.pause()
            self._remember_now()
        self._sleep_off()
        self.now.setText("The sleep timer stopped the Player." if not self.recording else "Recording goes on without sound.")

    # ================================================================ TV: films of the provider, pause and rewind
    def _memkey(self) -> str:
        """What the film is remembered by (a provider's link has the password in it: never that)."""
        if self._item is not None:
            return "" if self._item.kind == "archive" else iptv_more.memory_key(self._item)
        return self.current

    def play_tv_film(self, ch) -> None:
        """A film, an episode, or what was on before (TvPanel)."""
        if self.recording:
            self.toggle_record()
        self._remember_now()
        self.tv.stopped()
        self._after_removed = None
        self._clear_ab(quiet=True)
        self._last_kind, self._item, self._last_item = "tv_film", ch, ch
        self.current, self.current_title = ch.url, ch.name
        at = self.memory.resume_pos(self._memkey()) if self._memkey() and getattr(self.s, "player_resume", True) else None
        self._resume_at = at or 0.0
        self._ended_handled = self._error_shown = False
        options = self._new_film(remembered=bool(self._memkey()))
        self._show_stage()
        if self.cast.cast:
            self._cast_current()
            return
        self.engine.load(ch.url, options, start=self._resume_at, headers=ch.headers)
        self.now.setText(ch.name)
        self._show_resume()
        self._refresh_marks()
        self._reapply_fx()

    def _tv_said(self, words: str) -> None:
        if words:
            self.now.setText(words)
            self.fs_bar.info.setText(words)
            if self.current:
                self.engine.show_text(words, 4000)

    def _live_state(self, st: dict) -> None:
        """Live TV: the bar is the part that is kept, its right end is now."""
        tv = self.engine.full and not self.cast.cast and self.tv.playing_channel() is not None
        got = self.engine.live_range() if tv and self.current else None
        if got is not None and (self._live_now is None or got[0] < self._live_now[0] - 5):
            self._live_lag = got[1] - st["pos"]                            # (just begun: this is "now")
        self._live_now = got
        if got is not None:
            self._live_lag = min(self._live_lag, max(0.0, got[1] - st["pos"]))
            end = max(got[0], got[1] - self._live_lag)
            st["pos"], st["dur"] = min(max(0.0, st["pos"] - got[0]), end - got[0]), end - got[0]
        behind = got is not None and st["dur"] - st["pos"] > 4
        for b in self._bars:
            b.from_live = got is not None
        self.live_b.setVisible(got is not None)
        self.live_b.setEnabled(behind)

    def _time_text(self, st: dict) -> str:
        if self._live_now is not None:
            behind = st["dur"] - st["pos"]
            return f"−{clock(behind)}" if behind > 4 else "Live"
        return f"{clock(st['pos'])} / {clock(st['dur'])}"

    def _live_seek(self, t: float) -> None:
        a, b = self._live_now
        self.engine.seek(max(a + 0.3, min(t, b - self._live_lag)))

    def go_live(self) -> None:
        """Back to what is being sent now."""
        if self._live_now is None:
            return
        self._live_seek(self._live_now[1])
        self.engine.play()
        self.osd("Live")

    def _close_film_parts(self) -> None:
        self._next_timer.stop()
        self._speech_stop(quiet=True)
        self.home.close_all()


