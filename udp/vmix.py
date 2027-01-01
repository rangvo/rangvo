"""The whole mix in one click (30 Dec 2026; the owner's friends: "mixing in one click" was missing – every part of it was there,
five tools apart): voices cleaned and equally loud, music under them and lower while someone speaks, the finished file as
loud as the apps expect. Nothing is baked in: volumes, keyframes and effects can all be changed by hand afterwards.

Who is a voice is measured, not guessed from names: a sound that belongs to a picture, or one with real pauses in it, with speech
heard by the voice detector; a steady sound without pauses is music."""
from __future__ import annotations

import logging

from . import vaudio, vsmart
from .vquick import LOUD_TARGET, _voice_spans, voice_fx

log = logging.getLogger(__name__)
VOICE_AT, MUSIC_AT, DUCK = -20.0, -28.0, -10.0        # dBFS (the loud moments of a voice, the middle of the music), dB under speech
LISTEN = 180.0                                        # seconds of each sound listened to


def _facts(audio) -> dict | None:
    import numpy as np
    lv = np.asarray(vsmart.levels(audio), dtype=float) if audio is not None and len(audio) else np.array([])
    if lv.size < 25:
        return None
    low, mid, high = (float(np.percentile(lv, q)) for q in (10, 50, 90))
    return {"low": low, "mid": mid, "high": high}


def _speaking(p, c, pauses: bool) -> list:
    """Where someone speaks in a clip, on the timeline. The detector knows ordinary speech; of singing, whispering or a voice
    through a bad telephone it hears only scraps, and the music would stay loud over the rest (found on the owner's PC, 30 Dec
    2026). A sound with real pauses in it, of which it hears less than a quarter: everything louder than its background."""
    spans = _voice_spans(p, c)
    if not pauses:
        return spans
    loud = []
    for a, b in vaudio.voice_spans(vsmart.read_sound(p.media_of(c).path, c.inp, c.dur), vsmart.RATE, "level"):
        a, b = max(c.start, c.start + a), min(c.end, c.start + b)
        if b - a > 0.05:
            loud.append((a, b))
    return loud if sum(b - a for a, b in spans) < 0.25 * sum(b - a for a, b in loud) else spans


def find(p, clip_ids: list, o: dict, say, stop) -> dict:
    """What a SmartDialog wants: {"ok", "summary", "edit", "done"}. Looks at every sound on the timeline."""
    kinds = {t.id: t for t in p.tracks}
    linked_sound = {c.link for c in p.clips if c.link and kinds[c.track].kind == "audio"}
    sounds = [c for c in p.clips if not p.media_of(c).generated and not kinds[c.track].muted and
              (kinds[c.track].kind == "audio" or p.media_of(c).has_audio and c.link not in linked_sound and not c.link)]
    if not sounds:
        raise vsmart.SmartError("There is no sound on the timeline yet")
    voices, music, quiet, plan = [], [], [], {}
    heard: dict = {}
    for i, c in enumerate(sounds):
        if stop is not None and stop.is_set():
            raise vsmart.Stopped()
        m = p.media_of(c)
        say(f"Listening to {m.label}…", 0.05 + 0.6 * i / len(sounds))
        key = (m.path, round(c.inp, 2), round(min(c.span(), LISTEN), 2))
        if key not in heard:
            try:
                audio = vsmart.read_sound(m.path, c.inp, min(c.span(), LISTEN), stop,
                                          lambda x, i=i: say(None, 0.05 + 0.6 * (i + x) / len(sounds)))
            except vsmart.Stopped:
                raise
            except Exception:  # noqa: BLE001 – (one file that can't be read never stops the others)
                log.info("mix: %s can't be read", m.label)
                audio = None
            f = _facts(audio)
            if f is not None:
                pauses = f["high"] - f["low"] >= 18
                f["voice"] = f["high"] > -60 and (bool(c.link) or pauses) and \
                    bool(vaudio.voice_spans(audio, vsmart.RATE, "voice") or pauses)
                f["pauses"] = pauses
                f["fx"] = voice_fx(audio) if f["voice"] else []
            heard[key] = f
        f = heard[key]
        if f is None or f["high"] <= -60:
            quiet.append(c)
        elif f["voice"]:
            voices.append(c)
            plan[c.id] = {"gain": round(max(-18.0, min(18.0, VOICE_AT - f["high"])), 1), "fx": [] if c.afx else f["fx"]}
        elif c.link:
            quiet.append(c)                                 # (the sound of a place, a crowd: left as it is)
        else:
            music.append(c)
            plan[c.id] = {"gain": round(max(-30.0, min(12.0, MUSIC_AT - f["mid"])), 1)}
    if not voices:                                          # (only music: nothing to go under – as loud as it wants to be)
        for c in music:
            plan[c.id]["gain"] = round(max(-18.0, min(12.0, -18.0 - heard[(p.media_of(c).path, round(c.inp, 2), round(
                min(c.span(), LISTEN), 2))]["mid"])), 1)
    spans = []
    if voices and music:
        for i, c in enumerate(voices):
            if stop is not None and stop.is_set():
                raise vsmart.Stopped()
            say("Where someone speaks…", 0.65 + 0.3 * i / len(voices))
            if not c.retimed():
                spans += _speaking(p, c, heard[(p.media_of(c).path, round(c.inp, 2), round(min(c.span(), LISTEN), 2))]["pauses"])
            else:
                spans.append((c.start, c.end))
        spans = vaudio.merge_spans(spans, 0.4)
        for c in music:
            plan[c.id]["duck"] = vaudio.duck_points(spans, c.start, c.end, DUCK, 0.3, 0.7)

    def edit(q):
        for cid, what in plan.items():
            c = next((x for x in q.clips if x.id == cid), None)
            if c is None or q.track(c.track).locked:
                continue
            q.set_gain([cid], what["gain"])
            if q.track(c.track).kind == "audio":
                if what.get("fx"):
                    q.set_afx([cid], vaudio.clean_fx(what["fx"]))
                if what.get("duck"):
                    q.set_vol_points(cid, what["duck"])
        q.quick = {**(q.quick or {}), "loud": LOUD_TARGET}
    said = []
    if voices:
        said.append(f"{len(voices)} voice clip{'s' if len(voices) > 1 else ''} cleaned and equally loud")
    if music:
        said.append(f"{len(music)} music clip{'s' if len(music) > 1 else ''} " +
                    ("under the voice, lower while someone speaks" if voices else "set to a good level"))
    if quiet:
        said.append(f"{len(quiet)} left as {'they are' if len(quiet) > 1 else 'it is'} (no voice, no music)")
    return {"ok": bool(plan), "edit": edit, "done": "The sound is mixed",
            "summary": ("; ".join(said) + f". The finished file will be {LOUD_TARGET:g} LUFS, as YouTube and Instagram expect. "
                        "Apply – one Ctrl+Z takes it all back.") if plan else "Nothing to mix: no voice and no music was heard."}
