"""One-click fixes on the clips picked in the video editor (Phase 86).

The Quick edit engines (vquick: auto colour, the stabiliser, the clear-voice chain, the handheld sway; vsmart: the
pauses, the speaker) applied to the clips you picked on the timeline – each one a single Undo step, and the ones that
stay on the clip (colour, steady, clear voice, handheld feel) switched off again with a second click.

Every fix is done in two halves, so the slow part never holds up the window:
  find_<fix>(project copy, ids, …)  – reads the files (any thread); returns a plain result
  apply_<fix>(project, result)      – changes the project (the window's thread, inside EditorTab.apply)
and remove_<fix>(project, ids) takes a lasting fix off again.

What a clip carries is noted in Clip.fixes: {"colour": True, "steady": "Remove tremble", "orig": <media id before steadying>,
"voice": True, "handheld": "Walking", "hh_scale": <the zoom it added>} – so the buttons show what is on, and taking a
fix off gives back exactly what was there."""
from __future__ import annotations

import os

from . import vaudio, vquick, vsmart
from . import vedit as ve


class FixError(Exception):
    pass


# ====================================================================== which clips
def targets(p: ve.Project, ids) -> tuple[list[ve.Clip], list[ve.Clip]]:
    """(picture clips, sound clips) for the picked clips: a video clip stands for its sound too and a sound clip for
    its picture (linked clips); made-in-the-editor clips (titles, shapes) have no file to fix."""
    ids = [i for i in ids if any(c.id == i for c in p.clips)]
    every = p.linked(ids) if ids else set()
    pics = [p.clip(i) for i in every if p.track(p.clip(i).track).kind == "video"
            and not p.media_of(p.clip(i)).generated and p.media_of(p.clip(i)).kind in ("video", "image")]
    snds = [c for c in p.sounds(ids)] if ids else []
    order = lambda c: (c.start, c.track)  # noqa: E731
    return sorted(pics, key=order), sorted(snds, key=order)


def state(p: ve.Project, ids) -> dict:
    """What the picked clips have on (the first one decides) and what can be done to them:
    {"colour": bool, "steady": "" | strength, "voice": bool, "handheld": "" | style, "pictures": n, "videos": n,
     "sounds": n}."""
    pics, snds = targets(p, ids)
    vids = [c for c in pics if p.media_of(c).kind == "video"]
    pc = pics[0].fixes if pics else {}
    vc = vids[0].fixes if vids else {}
    sc = snds[0].fixes if snds else {}
    steady = vquick.steady_mode(vc["steady"]) if vc.get("steady") else ""      # (Phase 90: old names mapped)
    return {"colour": bool(pc.get("colour")), "steady": steady, "voice": bool(sc.get("voice")),
            "handheld": pc.get("handheld", ""), "pictures": len(pics), "videos": len(vids), "sounds": len(snds)}


def _need(cs, what: str):
    if not cs:
        raise FixError(what)
    return cs


# ====================================================================== colour & light
def find_colour(p: ve.Project, ids, stop=None, say=None) -> dict:
    """{clip id: grade} – each picture clip's own auto colour (vquick.grade_for on its frames)."""
    pics = _need(targets(p, ids)[0], "Pick a video or picture clip first")
    out = {}
    for k, c in enumerate(pics):
        if stop is not None and stop.is_set():
            raise vquick.Stopped()
        m = p.media_of(c)
        if say:
            say(f"Looking at the colour of {m.label}…", k / len(pics))
        rotate = 0 if c.fixes.get("steady") else m.rotate        # (a steadied copy is already upright)
        out[c.id] = vquick.auto_grade(m.path, c.inp, max(0.1, c.span()), rotate)
    return out


def apply_colour(p: ve.Project, grades: dict) -> int:
    n = 0
    for cid, g in grades.items():
        if not any(c.id == cid for c in p.clips):
            continue
        c = p.clip(cid)
        p.set_grade([cid], None)
        if g:
            p.set_grade([cid], g)
        c.fixes["colour"] = True
        n += 1
    if not n:
        raise ve.EditError("The clips were removed meanwhile")
    return n


def remove_colour(p: ve.Project, ids) -> None:
    pics = _need(targets(p, ids)[0], "Pick a video or picture clip first")
    p.set_grade([c.id for c in pics], None)
    for c in pics:
        c.fixes.pop("colour", None)


# ====================================================================== steady the shake
def find_steady(p: ve.Project, ids, strength: str = "Remove tremble", stop=None, say=None) -> dict:
    """{media id: steadied copy's path, or "" when it is steady already} – one copy per file (in the Quick edit
    folder, reused)."""
    vids = [c for c in targets(p, ids)[0] if p.media_of(c).kind == "video"]
    _need(vids, "Pick a video clip first (pictures don't shake)")
    strength = vquick.steady_mode(strength)
    files: dict = {}
    for c in vids:
        mid = c.fixes.get("orig") or c.media                     # (always from the original file)
        if mid in files or mid not in p.media:
            continue
        files[mid] = p.media[mid]
    out, zooms = {}, []
    for k, (mid, m) in enumerate(files.items()):
        if not os.path.isfile(m.path):
            raise FixError(f"{m.label} isn't where it was – find the file first")
        dst = vquick.steady_name(m.path, strength)
        if os.path.exists(dst):
            os.utime(dst)
            out[mid] = dst
            zooms.append(vquick.steady_info(dst).get("zoom", 0.0))
            continue
        if say:
            say(f"Steadying {m.label}…", k / len(files))
        info = vquick.steady(m.path, dst, strength, m.rotate,
                             (lambda f, k=k: say(None, (k + f) / len(files))) if say else None, stop)
        out[mid] = "" if info.get("skipped") else dst
        if not info.get("skipped"):
            zooms.append(info.get("zoom", 0.0))
            strength = info.get("mode", strength)             # (a tripod lock that had to follow the camera)
    return {"strength": strength, "files": out, "zoom": max(zooms) if zooms else 0.0}


def apply_steady(p: ve.Project, found: dict, ids) -> tuple[int, int]:
    """The picked video clips play their steadied copy (same length, same sound). Returns (steadied, already
    steady)."""
    strength, files = found["strength"], found["files"]
    done = still = 0
    added: dict = {}
    for c in [x for x in targets(p, ids)[0] if p.media_of(x).kind == "video"]:
        orig = c.fixes.get("orig") or c.media
        path = files.get(orig)
        if path is None:
            continue
        if not path:
            still += 1
            continue
        if path not in added:
            sm = ve.probe(path)
            sm.name = f"{p.media[orig].label} (steady)"
            p.media[sm.id] = sm
            added[path] = sm
        sm = added[path]
        p._check_locked([c.track])
        c.media = sm.id
        c.dur = min(c.dur, max(0.04, sm.duration - c.inp))
        c.fixes["orig"] = orig
        c.fixes["steady"] = strength
        done += 1
    _drop_unused(p)
    return done, still


def remove_steady(p: ve.Project, ids) -> None:
    vids = [c for c in targets(p, ids)[0] if c.fixes.get("steady")]
    _need(vids, "None of the picked clips is steadied")
    for c in vids:
        p._check_locked([c.track])
        if c.fixes.get("orig") in p.media:
            c.media = c.fixes["orig"]
        for k in ("steady", "orig"):
            c.fixes.pop(k, None)
    _drop_unused(p)


def _drop_unused(p: ve.Project) -> None:
    """Steadied copies no clip uses any more leave the bin (the originals always stay)."""
    used = {c.media for c in p.clips}
    for mid, m in list(p.media.items()):
        if mid not in used and m.name.endswith("(steady)"):
            del p.media[mid]


def keep_alive(p: ve.Project) -> None:
    """A project using steadied copies was opened or saved: they are in use (Quick edit's folder removes copies
    unused for 30 days)."""
    folder = os.path.normcase(os.path.abspath(vquick._cache_dir()))
    for m in p.media.values():
        try:
            if os.path.normcase(os.path.dirname(os.path.abspath(m.path))) == folder and os.path.isfile(m.path):
                os.utime(m.path)
        except OSError:
            pass


# ====================================================================== clear voice
def find_voice(p: ve.Project, ids, stop=None, say=None) -> dict:
    """{sound clip id: effect chain} – fitted to each recording (its noise and its voice measured)."""
    snds = _need(targets(p, ids)[1], "Pick a clip with sound first")
    out = {}
    for k, c in enumerate(snds):
        if stop is not None and stop.is_set():
            raise vquick.Stopped()
        if say:
            say("Listening to the voice…", k / len(snds))
        try:
            audio = vsmart.read_sound(p.media_of(c).path, c.inp, min(c.span(), 120.0), stop,
                                      (lambda f, k=k: say(None, (k + f) / len(snds))) if say else None)
        except vquick.Stopped:
            raise
        except Exception:  # noqa: BLE001  (unreadable: the plain chain)
            audio = None
        out[c.id] = vaudio.clean_fx(vquick.voice_fx(audio))
    return out


def apply_voice(p: ve.Project, chains: dict) -> int:
    n = 0
    for cid, fx in chains.items():
        if not any(c.id == cid for c in p.clips):
            continue
        c = p.clip(cid)
        if not c.fixes.get("voice"):
            c.fixes["afx_before"] = list(c.afx)                  # (what was there – given back when it is taken off)
        p.set_afx([cid], fx)
        c.fixes["voice"] = True
        n += 1
    if not n:
        raise ve.EditError("The clips were removed meanwhile")
    return n


def remove_voice(p: ve.Project, ids) -> None:
    snds = [c for c in targets(p, ids)[1] if c.fixes.get("voice")]
    _need(snds, "None of the picked clips has Clear voice")
    for c in snds:
        p.set_afx([c.id], c.fixes.pop("afx_before", []))
        c.fixes.pop("voice", None)


# ====================================================================== handheld feel
HANDHELD_KEYS = ("x", "y", "rotation")


def apply_handheld(p: ve.Project, ids, style: str = "Breathing") -> int:
    """A slow, never-repeating sway on the picked picture clips (keyframes, so it can be changed in Motion)."""
    pics = _need(targets(p, ids)[0], "Pick a video or picture clip first")
    style = style if style in vquick.HANDHELD else "Breathing"
    tall = p.height > p.width
    for c in pics:
        p._check_locked([c.track])
        if c.fixes.get("handheld"):
            _take_off_handheld(c)
        keys = vquick.handheld_keys(c.inp, c.span(), style, seed=abs(hash(c.id)) % 1000, x=not tall)
        scale = keys.pop("scale")
        c.fixes["hh_before"] = {k: c.keys[k] for k in HANDHELD_KEYS if k in c.keys}
        for name, ks in keys.items():
            c.keys[name] = ks
        c.props["scale"] = round(float(c.props.get("scale", 1.0)) * scale, 4)
        c.fixes["handheld"] = style
        c.fixes["hh_scale"] = scale
    return len(pics)


def _take_off_handheld(c: ve.Clip) -> None:
    for k in HANDHELD_KEYS:
        c.keys.pop(k, None)
    c.keys.update(c.fixes.pop("hh_before", {}) or {})
    sc = float(c.fixes.pop("hh_scale", 1.0) or 1.0)
    v = float(c.props.get("scale", 1.0)) / sc
    if abs(v - 1.0) < 1e-4:
        c.props.pop("scale", None)
    else:
        c.props["scale"] = round(v, 4)
    c.fixes.pop("handheld", None)


def remove_handheld(p: ve.Project, ids) -> None:
    pics = [c for c in targets(p, ids)[0] if c.fixes.get("handheld")]
    _need(pics, "None of the picked clips has the handheld feel")
    for c in pics:
        p._check_locked([c.track])
        _take_off_handheld(c)


# ====================================================================== cut the pauses
def find_pauses(p: ve.Project, ids, stop=None, say=None) -> dict:
    """{sound clip id: [(timeline start, end)]} – the quiet stretches (found by the sound's own level). A clip that
    would lose 90 % or more (all quiet, or no voice in it) is left alone."""
    snds = _need(targets(p, ids)[1], "Pick a clip with sound first")
    out, skipped = {}, 0
    for k, c in enumerate(snds):
        if stop is not None and stop.is_set():
            raise vquick.Stopped()
        if c.retimed():
            skipped += 1
            continue
        if say:
            say("Finding the pauses…", k / len(snds))
        found, _thr = vsmart.quiet_in(p.media_of(c).path, c.inp, c.dur, 0.6, vsmart.PAUSE_PAD, stop,
                                      (lambda f, k=k: say(None, (k + f) / len(snds))) if say else None)
        total = sum(b - a for a, b in found)
        if found and total < 0.9 * c.dur:
            out[c.id] = [(c.start + a, c.start + b) for a, b in found]
        elif found:
            skipped += 1
    return {"ranges": out, "skipped": skipped}


def apply_pauses(p: ve.Project, found: dict) -> float:
    """The pauses cut out (the clips after move up). Returns the seconds taken out."""
    removed = 0.0
    # (the latest clip first, so the times of the earlier ones still hold)
    for cid, ranges in sorted(found["ranges"].items(), key=lambda kv: -min(a for a, _b in kv[1])):
        if any(c.id == cid for c in p.clips):
            removed += p.remove_ranges(cid, ranges) or 0.0
    return removed


# ====================================================================== tall 9:16, following the speaker
def find_tall(p: ve.Project, ids, stop=None, say=None) -> dict:
    """{picture clip id: [(file time, subject x)]} – where the speaker (a face, else the movement) is."""
    vids = [c for c in targets(p, ids)[0] if p.media_of(c).kind == "video"]
    _need(vids, "Pick a video clip first")
    out = {}
    for k, c in enumerate(vids):
        if stop is not None and stop.is_set():
            raise vquick.Stopped()
        m = p.media_of(c)
        if say:
            say(f"Following the speaker in {m.label}…", k / len(vids))
        tr, _how = vsmart.subject_track(m.path, c.inp, c.span(), 0.2,
                                        (lambda f, k=k: say(None, (k + f) / len(vids))) if say else None, stop)
        out[c.id] = vsmart.keyframes(tr)
    return out


def apply_tall(p: ve.Project, tracks: dict) -> int:
    """The project becomes 9:16 (1080 × 1920) and each picked clip fills it, following its speaker."""
    if not (p.height > p.width):
        p.set_aspect(9, 16)
    n = 0
    for cid, kf in tracks.items():
        if any(c.id == cid for c in p.clips):
            p.apply_reframe(cid, kf)
            n += 1
    return n
