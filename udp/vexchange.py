"""Timelines in and out of other editors (Phase 59), finding moved files, and a project packed with its files.

No widgets here. Every import returns (project, notes) – the notes say in plain words what could not be brought
over (an effect the other editor has and this one doesn't, a nested sequence …); nothing fails silently.

* OpenTimelineIO (.otio) – Kdenlive, DaVinci Resolve, and this app's own export (whose `udp` metadata brings every
  setting back: motion, colour, sound, speed, titles …).
* Final Cut Pro 7 XML (xmeml, .xml) – Adobe Premiere Pro's "Export → Final Cut Pro XML", DaVinci Resolve, Avid
  (through it). Read and written.
* FCPXML (.fcpxml) – Final Cut Pro X and DaVinci Resolve: the primary storyline, connected clips (lanes), gaps,
  transitions.
* CMX 3600 EDL (.edl) – the oldest list there is (Resolve, Avid, Premiere): events with their source and record
  times; the files are found by their clip names next to the EDL.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from fractions import Fraction

from . import vaudio
from . import vedit as ve

IMPORT_FILTER = ("Timelines (*.otio *.xml *.fcpxml *.edl);;OpenTimelineIO (*.otio);;Final Cut Pro XML – Premiere, "
                 "Resolve (*.xml);;FCPXML – Final Cut Pro, Resolve (*.fcpxml);;EDL (*.edl);;All files (*)")
MAX_XML = 64 * 1024 * 1024                 # (a timeline file bigger than this is not a timeline)


class ExchangeError(ValueError):
    """The file can't be read as a timeline – said in plain words."""


# ------------------------------------------------------------------ shared helpers
def url_to_path(u: str) -> str:
    """A file address as written by editors (file:///C:/…, file://localhost/C%3a/…, a plain path) as a path."""
    u = (u or "").strip()
    if u.lower().startswith("file:"):
        rest = u[5:]
        if rest.startswith("//"):
            rest = rest[2:]
            host, _, rest = rest.partition("/")
            rest = "/" + rest
            if host and host.lower() != "localhost":
                rest = "//" + host + rest                   # (a network share)
        rest = urllib.parse.unquote(rest)
        if re.match(r"^/[A-Za-z]:[/\\]", rest):
            rest = rest[1:]                                # (/C:/… → C:/…)
        u = rest
    else:
        u = urllib.parse.unquote(u) if "%" in u else u
    return os.path.normpath(u) if u else u


def path_to_url(path: str) -> str:
    p = os.path.abspath(path).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return "file://localhost" + urllib.parse.quote(p, safe="/:")


class _Builder:
    """Builds a project from another editor's clips: files read once (or kept as missing), tracks made as needed,
    linked picture + sound kept together."""

    def __init__(self, fps: float = 25.0):
        self.p = ve.Project.new()
        self.p.tracks = []
        self.p.fps = fps
        self.notes: list[str] = []
        self._media: dict[str, ve.Media] = {}
        self.vtracks: list[ve.Track] = []                  # bottom (V1) first
        self.atracks: list[ve.Track] = []

    def note(self, text: str):
        if text not in self.notes:
            self.notes.append(text)

    def track(self, kind: str, index: int, name: str = "") -> ve.Track:
        """The kind's track number `index` (0 = V1 / A1), made with the ones below it if needed."""
        lst = self.vtracks if kind == "video" else self.atracks
        while len(lst) <= index:
            n = len(lst) + 1
            t = ve.Track(ve._id(), kind, f"{'V' if kind == 'video' else 'A'}{n}")
            lst.append(t)
        if name:
            lst[index].name = name[:20]
        return lst[index]

    def media(self, path: str, kind_hint: str, duration: float = 0.0, name: str = "") -> ve.Media:
        key = os.path.normcase(os.path.abspath(path)) if path else f"missing:{name}"
        m = self._media.get(key)
        if m is not None:
            return m
        m = None
        if path and os.path.isfile(path):
            try:
                m = ve.probe(path)
            except Exception as e:  # noqa: BLE001
                self.note(f"{os.path.basename(path)} couldn't be read ({e}) – its clips are red")
        if m is None:
            m = ve.Media(ve._id(), path or name, kind_hint, duration=max(0.0, duration),
                         has_video=kind_hint == "video", has_audio=kind_hint in ("audio", "video"), name=name)
            if path and not os.path.isfile(path):
                self.note(f"Not on this PC: {path} – use Find missing files to point to it")
        self.p.media[m.id] = m
        self._media[key] = m
        return m

    def clip(self, m: ve.Media, track: ve.Track, start: float, inp: float, dur: float, **extra) -> ve.Clip | None:
        if dur <= 1e-6:
            return None
        c = ve.Clip(ve._id(), m.id, track.id, max(0.0, start), max(0.0, inp), dur)
        for k, v in extra.items():
            setattr(c, k, v)
        self.p.clips.append(c)
        return c

    def finish(self, width: int = 0, height: int = 0) -> ve.Project:
        p = self.p
        if not self.vtracks:
            self.track("video", 0)
        if not self.atracks:
            self.track("audio", 0)
        p.tracks = list(reversed(self.vtracks)) + self.atracks
        if width and height:
            p.width, p.height = int(width) + int(width) % 2, int(height) + int(height) % 2
        else:
            vid = next((m for m in p.media.values() if m.kind == "video" and m.width and m.height), None)
            if vid is not None:
                p.width, p.height = vid.width + vid.width % 2, vid.height + vid.height % 2
        p.profile_set = True
        # (on the frame grid; clips that ended up on top of each other on one track are moved to a new track)
        for c in p.clips:
            c.start, c.dur = p.q(c.start), max(p.frame(), p.q(c.dur))
        self._untangle()
        return p

    def _untangle(self):
        p = self.p
        for tr in list(p.tracks):
            cs = sorted((c for c in p.clips if c.track == tr.id), key=lambda c: c.start)
            end = -1.0
            for c in cs:
                if c.start < end - 1e-6:
                    extra = next((t for t in p.tracks_of(tr.kind) if t.id != tr.id and p._free(t.id, c.start,
                                                                                                c.end)), None)
                    if extra is None:
                        extra = p.add_track(tr.kind)
                    c.track = extra.id
                    self.note("Some clips overlapped on a track – they were put on another track")
                else:
                    end = c.end

    def kind(self, c: ve.Clip) -> str:
        """The kind of track a clip is on (before the project has its tracks)."""
        return "video" if any(t.id == c.track for t in self.vtracks) else "audio"

    def link_pairs(self, pairs: list[list[ve.Clip]]):
        for group in pairs:
            group = [c for c in group if c is not None]
            if len(group) >= 2:
                lk = ve._id()
                for c in group:
                    c.link = lk

    def guess_links(self):
        """Picture and sound of the same file at the same place and length belong together."""
        by = {}
        for c in self.p.clips:
            if c.link:
                continue
            key = (c.media, round(c.start, 3), round(c.dur, 3), round(c.inp, 3))
            by.setdefault(key, []).append(c)
        for group in by.values():
            kinds = {self.kind(c) for c in group}
            if len(group) >= 2 and kinds == {"video", "audio"}:
                self.link_pairs([group])


# ------------------------------------------------------------------ OpenTimelineIO
def _rt(d) -> float:
    if not isinstance(d, dict):
        return 0.0
    rate = float(d.get("rate") or 1.0)
    return float(d.get("value") or 0.0) / (rate or 1.0)


def _rt_rate(d) -> float:
    return float(d.get("rate") or 0.0) if isinstance(d, dict) else 0.0


def _range(d) -> tuple[float, float]:
    if not isinstance(d, dict):
        return 0.0, 0.0
    return _rt(d.get("start_time")), _rt(d.get("duration"))


def import_otio(path: str) -> tuple[ve.Project, list[str]]:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise ExchangeError(f"Not an OpenTimelineIO file: {e}") from None
    if not str(d.get("OTIO_SCHEMA", "")).startswith("Timeline"):
        raise ExchangeError("This .otio file has no timeline in it")
    stack = d.get("tracks") or {}
    tracks = stack.get("children") or []
    rates = Counter()
    for tr in tracks:
        for ch in tr.get("children") or []:
            r = _rt_rate((ch.get("source_range") or {}).get("duration"))
            if r:
                rates[round(r, 3)] += 1
    meta = ((d.get("metadata") or {}).get("udp") or {})
    fps = rates.most_common(1)[0][0] if rates else 25.0
    b = _Builder(fps)
    base = os.path.dirname(os.path.abspath(path))
    vi = ai = 0
    for tr in tracks:
        if tr.get("OTIO_SCHEMA", "").split(".")[0] != "Track":
            b.note("A nested stack of tracks was left out")
            continue
        kind = "audio" if str(tr.get("kind", "Video")).lower() == "audio" else "video"
        t = b.track(kind, vi if kind == "video" else ai, tr.get("name") or "")
        if kind == "video":
            vi += 1
        else:
            ai += 1
        tmeta = (tr.get("metadata") or {}).get("udp") or {}
        if kind == "audio" and tmeta:
            t.volume_db = float(tmeta.get("volume_db", 0.0) or 0.0)
            t.pan = float(tmeta.get("pan", 0.0) or 0.0)
            t.fx = vaudio.clean_fx(tmeta.get("fx"))
        t.muted = not tr.get("enabled", True)
        pos = 0.0
        pending = None                                   # a transition before the next clip
        for ch in tr.get("children") or []:
            schema = str(ch.get("OTIO_SCHEMA", "")).split(".")[0]
            if schema == "Gap":
                pos += _range(ch.get("source_range"))[1]
                continue
            if schema == "Transition":
                pending = ch
                continue
            if schema != "Clip":
                b.note(f"A {schema} item was left out (nested sequences aren't supported)")
                pos += _range(ch.get("source_range"))[1]
                continue
            inp, dur = _range(ch.get("source_range"))
            refs = ch.get("media_references") or {}
            ref = refs.get(ch.get("active_media_reference_key") or "DEFAULT_MEDIA") if refs else \
                ch.get("media_reference")
            ref = ref or {}
            rs = str(ref.get("OTIO_SCHEMA", "")).split(".")[0]
            um = (ch.get("metadata") or {}).get("udp") or {}
            extra = {}
            if rs == "GeneratorReference" and ref.get("generator_kind") in ve.GEN_KINDS:
                m = b.p.gen_media(ref["generator_kind"])
                extra["gen"] = copy.deepcopy(ref.get("parameters") or {})
            else:
                target = url_to_path(ref.get("target_url") or "") if rs == "ExternalReference" else ""
                if target and not os.path.isabs(target):
                    target = os.path.normpath(os.path.join(base, target))
                avail = _range(ref.get("available_range"))[1]
                m = b.media(target, kind, avail, ch.get("name") or ref.get("name") or "")
            speed, reverse = 1.0, False
            for fx in ch.get("effects") or []:
                name = str(fx.get("OTIO_SCHEMA", "")).split(".")[0]
                if name in ("LinearTimeWarp", "FreezeFrame"):
                    sc = float(fx.get("time_scalar", 1.0) or 0.0)
                    if abs(sc) > 1e-6:
                        speed, reverse = abs(sc), sc < 0
                elif fx.get("effect_name") or fx.get("name"):
                    b.note(f"The effect “{fx.get('effect_name') or fx.get('name')}” was left out")
            if um:                                         # (this app's own: every setting back)
                for k in ("gain_db", "fit", "props", "keys", "trans", "gen", "fade_in", "fade_out", "speed",
                          "reverse", "ramp", "grade", "look_group", "pan", "channels", "afx", "vol_keys", "flow", "link"):
                    if k in um:
                        extra[k] = copy.deepcopy(um[k])
            else:
                if abs(speed - 1.0) > 1e-6 or reverse:
                    extra.update(speed=speed, reverse=reverse)
            tl_dur = dur                                   # (a time warp doesn't change the clip's length on the track)
            c = b.clip(m, t, pos, inp, tl_dur, **extra)
            if pending is not None and c is not None and not um:
                d_in = _rt(pending.get("in_offset")) + _rt(pending.get("out_offset"))
                ttype = (pending.get("metadata") or {}).get("udp", {}).get("type")
                c.trans = ve.clean_trans({"type": ttype or ("crossfade" if kind == "audio" else "dissolve"),
                                          "dur": d_in}, audio=kind == "audio")
            pending = None
            pos += tl_dur
    if meta.get("width") and meta.get("height"):
        p = b.finish(meta["width"], meta["height"])
    else:
        p = b.finish()
    if isinstance(meta.get("grades"), dict):                    # (30 Dec 2026: the groups' and the film's colour)
        p.grades = {str(k): copy.deepcopy(v) for k, v in meta["grades"].items() if isinstance(v, dict) and v}
    if "master_db" in meta:
        p.set_master(volume_db=meta.get("master_db") or 0.0, fx=meta.get("master_fx") or [])
    if not any(c.link for c in p.clips):
        b.guess_links()
    _clean(p)
    return p, b.notes


def _clean(p: ve.Project) -> None:
    """Every value read the same way as a saved project (clamped, known kinds only)."""
    q = ve.Project.from_dict(p.to_dict())
    p.media, p.tracks, p.clips = q.media, q.tracks, q.clips


# ------------------------------------------------------------------ Final Cut Pro 7 XML (xmeml)
def _parse_xml(path: str):
    try:
        if os.path.getsize(path) > MAX_XML:
            raise ExchangeError("The file is too big to be a timeline")
        # (no external entities or DTDs are fetched by ElementTree; a DOCTYPE line is simply skipped)
        return ET.parse(path).getroot()
    except ET.ParseError as e:
        raise ExchangeError(f"Not a readable XML file: {e}") from None


def _txt(el, path: str, default: str = "") -> str:
    x = el.find(path) if el is not None else None
    return (x.text or "").strip() if x is not None and x.text else default


def _rate(el) -> float:
    r = el.find("rate") if el is not None else None
    if r is None:
        return 0.0
    tb = float(_txt(r, "timebase", "0") or 0)
    ntsc = _txt(r, "ntsc", "FALSE").upper() == "TRUE"
    return tb * 1000 / 1001 if ntsc else tb


def import_xmeml(path: str) -> tuple[ve.Project, list[str]]:
    root = _parse_xml(path)
    if root.tag != "xmeml":
        raise ExchangeError("Not a Final Cut Pro XML file")
    seq = root.find(".//sequence")
    if seq is None:
        raise ExchangeError("There is no sequence in this XML file")
    fps = _rate(seq) or 25.0
    b = _Builder(round(fps, 3))
    sc = seq.find("media/video/format/samplecharacteristics")
    width = int(_txt(sc, "width", "0") or 0) if sc is not None else 0
    height = int(_txt(sc, "height", "0") or 0) if sc is not None else 0
    files: dict[str, ET.Element] = {}
    for f in seq.iter("file"):
        if f.get("id") and (f.find("pathurl") is not None or f.find("name") is not None):
            files.setdefault(f.get("id"), f)
    base = os.path.dirname(os.path.abspath(path))
    by_id: dict[str, ve.Clip] = {}
    links: list[list[str]] = []

    def frames(v: str) -> int:
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return -1

    for kind in ("video", "audio"):
        for ti, tr in enumerate(seq.findall(f"media/{kind}/track")):
            t = b.track(kind, ti)
            if _txt(tr, "enabled", "TRUE").upper() == "FALSE":
                t.muted = True
            items = list(tr)
            for k, it in enumerate(items):
                if it.tag != "clipitem":
                    continue
                if _txt(it, "enabled", "TRUE").upper() == "FALSE":
                    continue
                rate = _rate(it) or fps
                s, e = frames(_txt(it, "start")), frames(_txt(it, "end"))
                i_in = frames(_txt(it, "in"))
                if s < 0 or e < 0:                          # (-1: the edge is inside a transition – at its middle)
                    tr_before = next((x for x in reversed(items[:k]) if x.tag == "transitionitem"), None)
                    tr_after = next((x for x in items[k + 1:] if x.tag in ("transitionitem", "clipitem")), None)
                    if s < 0 and tr_before is not None:
                        ts, te = frames(_txt(tr_before, "start")), frames(_txt(tr_before, "end"))
                        s = (ts + te) // 2
                        i_in += s - ts
                    if e < 0 and tr_after is not None and tr_after.tag == "transitionitem":
                        ts, te = frames(_txt(tr_after, "start")), frames(_txt(tr_after, "end"))
                        e = (ts + te) // 2
                if s < 0 or e <= s:
                    b.note("A clip with an unknown place was left out")
                    continue
                fe = it.find("file")
                if fe is not None and fe.get("id") in files:
                    fe = files[fe.get("id")]
                speed, reverse, gain = 1.0, False, 0.0
                for eff in it.iter("effect"):
                    eid = (_txt(eff, "effectid") or _txt(eff, "name")).lower()
                    if eid in ("timeremap", "time remap"):
                        for prm in eff.iter("parameter"):
                            pid = _txt(prm, "parameterid")
                            if pid == "speed":
                                try:
                                    speed = max(ve.SPEED_MIN, abs(float(_txt(prm, "value", "100"))) / 100)
                                except ValueError:
                                    pass
                            elif pid == "reverse":
                                reverse = _txt(prm, "value", "FALSE").upper() == "TRUE"
                    elif eid in ("audiolevels", "audio levels"):
                        try:
                            v = float(_txt(eff.find("parameter"), "value", "1") or 1)
                            gain = 20 * math.log10(v) if v > 0 else -60.0
                        except (ValueError, AttributeError):
                            pass
                    elif eid and eid not in ("basic", "basic motion", "opacity", "crop"):
                        b.note(f"The effect “{_txt(eff, 'name') or eid}” was left out")
                    elif eid in ("basic", "basic motion", "crop"):
                        b.note("Premiere / Final Cut motion (position, scale, crop) was left out – set it again in "
                               "the Motion box")
                if fe is None:
                    b.note(f"“{_txt(it, 'name')}” has no file – left out")
                    continue
                target = url_to_path(_txt(fe, "pathurl"))
                if target and not os.path.isabs(target):
                    target = os.path.normpath(os.path.join(base, target))
                dur_f = frames(_txt(fe, "duration"))
                m = b.media(target, kind, dur_f / rate if dur_f > 0 else 0.0, _txt(fe, "name") or _txt(it, "name"))
                extra = {}
                if abs(speed - 1.0) > 1e-6 or reverse:
                    extra.update(speed=speed, reverse=reverse)
                if abs(gain) > 0.01 and kind == "audio":
                    extra["gain_db"] = round(max(-60.0, min(24.0, gain)), 2)
                c = b.clip(m, t, s / fps, max(0, i_in) / rate, (e - s) / fps, **extra)
                if c is None:
                    continue
                by_id[it.get("id") or c.id] = c
                prev = items[k - 1] if k > 0 else None
                if prev is not None and prev.tag == "transitionitem":
                    ts, te = frames(_txt(prev, "start")), frames(_txt(prev, "end"))
                    name = (_txt(prev, "effect/name") or "").lower()
                    ttype = ("crossfade" if kind == "audio" else "dip_black" if "black" in name else
                             "dip_white" if "white" in name else "wipe" if "wipe" in name else
                             "push" if "push" in name else "iris" if "iris" in name else "dissolve")
                    c.trans = ve.clean_trans({"type": ttype, "dur": max(1, te - ts) / fps}, audio=kind == "audio")
                group = [x.text.strip() for x in it.findall("link/linkclipref") if x.text]
                if group:
                    links.append(group)
    b.link_pairs([[by_id.get(i) for i in g] for g in links])
    if not any(c.link for c in b.p.clips):
        b.guess_links()
    p = b.finish(width, height)
    _clean(p)
    return p, b.notes


def export_xmeml(p: ve.Project, path: str, name: str = "") -> list[str]:
    """The timeline as Final Cut Pro 7 XML (Premiere Pro: File → Import; Resolve: File → Import Timeline). Returns
    notes on what other editors won't get."""
    notes: list[str] = []
    fps = p.fps
    tb = int(round(fps))
    ntsc = abs(fps - tb) > 1e-3

    def fr(t: float) -> str:
        return str(int(round(t * fps)))

    def rate(parent):
        r = ET.SubElement(parent, "rate")
        ET.SubElement(r, "timebase").text = str(tb)
        ET.SubElement(r, "ntsc").text = "TRUE" if ntsc else "FALSE"

    root = ET.Element("xmeml", version="4")
    seq = ET.SubElement(root, "sequence", id="sequence-1")
    ET.SubElement(seq, "name").text = name or "Timeline"
    ET.SubElement(seq, "duration").text = fr(p.duration())
    rate(seq)
    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    fmt = ET.SubElement(ET.SubElement(video, "format"), "samplecharacteristics")
    ET.SubElement(fmt, "width").text = str(p.width)
    ET.SubElement(fmt, "height").text = str(p.height)
    rate(fmt)
    audio = ET.SubElement(media, "audio")
    written: set[str] = set()
    ids = {c.id: f"clipitem-{i + 1}" for i, c in enumerate(p.clips)}
    groups: dict[str, list[ve.Clip]] = {}
    for c in p.clips:
        if c.link:
            groups.setdefault(c.link, []).append(c)
    for kind, parent in (("video", video), ("audio", audio)):
        tracks = list(reversed(p.tracks_of("video"))) if kind == "video" else p.tracks_of("audio")
        for t in tracks:
            te = ET.SubElement(parent, "track")
            for c in p.on_track(t.id):
                m = p.media_of(c)
                if m.generated:
                    notes.append("Titles, shapes and colour clips stay in this app (other editors don't have them)")
                    continue
                if c.trans and c.trans.get("dur"):
                    a = p.prev_adjacent(c)
                    if a is not None:
                        d = min(float(c.trans["dur"]), a.dur, c.dur)
                        ti = ET.SubElement(te, "transitionitem")
                        ET.SubElement(ti, "start").text = fr(c.start - d / 2)
                        ET.SubElement(ti, "end").text = fr(c.start + d / 2)
                        ET.SubElement(ti, "alignment").text = "center"
                        rate(ti)
                        eff = ET.SubElement(ti, "effect")
                        nm = "Cross Fade (+3dB)" if kind == "audio" else {"dip_black": "Dip to Black",
                                                                          "dip_white": "Dip to White"}.get(
                            c.trans.get("type"), "Cross Dissolve")
                        ET.SubElement(eff, "name").text = nm
                        ET.SubElement(eff, "effectid").text = nm
                        ET.SubElement(eff, "effecttype").text = "transition"
                        ET.SubElement(eff, "mediatype").text = kind
                        if kind == "video" and c.trans.get("type") not in ("dissolve", "dip_black", "dip_white"):
                            notes.append("Wipes, pushes and other transitions became cross dissolves")
                ci = ET.SubElement(te, "clipitem", id=ids[c.id])
                ET.SubElement(ci, "name").text = m.label
                ET.SubElement(ci, "enabled").text = "TRUE"
                ET.SubElement(ci, "duration").text = fr(m.duration if m.duration > 0 else c.inp + c.span())
                rate(ci)
                ET.SubElement(ci, "start").text = fr(c.start)
                ET.SubElement(ci, "end").text = fr(c.end)
                ET.SubElement(ci, "in").text = fr(c.inp)
                ET.SubElement(ci, "out").text = fr(c.inp + c.span())
                fid = "file-" + m.id
                fe = ET.SubElement(ci, "file", id=fid)
                if fid not in written:
                    written.add(fid)
                    ET.SubElement(fe, "name").text = os.path.basename(m.path)
                    ET.SubElement(fe, "pathurl").text = path_to_url(m.path)
                    rate(fe)
                    ET.SubElement(fe, "duration").text = fr(m.duration if m.duration > 0 else c.inp + c.span())
                    fm = ET.SubElement(fe, "media")
                    if m.has_video or m.kind in ("video", "image"):
                        sc = ET.SubElement(ET.SubElement(fm, "video"), "samplecharacteristics")
                        ET.SubElement(sc, "width").text = str(m.width or p.width)
                        ET.SubElement(sc, "height").text = str(m.height or p.height)
                    if m.has_audio:
                        ET.SubElement(ET.SubElement(fm, "audio"), "channelcount").text = "2"
                if kind == "audio":
                    st = ET.SubElement(ci, "sourcetrack")
                    ET.SubElement(st, "mediatype").text = "audio"
                    ET.SubElement(st, "trackindex").text = "1"
                if c.retimed():
                    flt = ET.SubElement(ET.SubElement(ci, "filter"), "effect")
                    ET.SubElement(flt, "name").text = "Time Remap"
                    ET.SubElement(flt, "effectid").text = "timeremap"
                    for pid, v in (("speed", f"{c.rate() * 100:.4g}"), ("reverse", "TRUE" if c.reverse else "FALSE")):
                        prm = ET.SubElement(flt, "parameter")
                        ET.SubElement(prm, "parameterid").text = pid
                        ET.SubElement(prm, "value").text = v
                    if c.ramp:
                        notes.append("Speed ramps became their average speed")
                if kind == "audio" and abs(c.gain_db) > 0.01:
                    flt = ET.SubElement(ET.SubElement(ci, "filter"), "effect")
                    ET.SubElement(flt, "name").text = "Audio Levels"
                    ET.SubElement(flt, "effectid").text = "audiolevels"
                    prm = ET.SubElement(flt, "parameter")
                    ET.SubElement(prm, "parameterid").text = "level"
                    ET.SubElement(prm, "value").text = f"{10 ** (c.gain_db / 20):.5f}"
                if c.link and len(groups.get(c.link, [])) > 1:
                    for o in groups[c.link]:
                        lk = ET.SubElement(ci, "link")
                        ET.SubElement(lk, "linkclipref").text = ids[o.id]
                        ET.SubElement(lk, "mediatype").text = p.track(o.track).kind
                if (p.grade_of(c) or not c.plain()) and kind == "video":
                    notes.append("Motion, colour and keyframes stay in this app (Final Cut XML gets the cuts)")
                if kind == "audio" and (c.afx or c.vol_keys):
                    notes.append("Sound effects and volume keyframes stay in this app")
    tree = ET.ElementTree(root)
    ET.indent(tree, "  ")
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n')
        tree.write(f, encoding="utf-8", xml_declaration=False)
    os.replace(tmp, path)
    return list(dict.fromkeys(notes))


# ------------------------------------------------------------------ FCPXML (Final Cut Pro X, Resolve)
def _ftime(v: str | None) -> Fraction:
    """FCPXML time: "3600s", "1001/30000s", "0s"."""
    v = (v or "0s").strip()
    if v.endswith("s"):
        v = v[:-1]
    try:
        return Fraction(v)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def import_fcpxml(path: str) -> tuple[ve.Project, list[str]]:
    root = _parse_xml(path)
    if root.tag != "fcpxml":
        raise ExchangeError("Not an FCPXML file")
    fmts, assets = {}, {}
    for f in root.iter("format"):
        fmts[f.get("id")] = f
    base = os.path.dirname(os.path.abspath(path))
    for a in root.iter("asset"):
        src = a.get("src")
        rep = a.find("media-rep")
        if rep is not None and rep.get("src"):
            src = rep.get("src")
        assets[a.get("id")] = (a, url_to_path(src or ""))
    seq = root.find(".//sequence")
    if seq is None:
        raise ExchangeError("There is no sequence (project) in this file")
    sf = fmts.get(seq.get("format"))
    fd = _ftime(sf.get("frameDuration")) if sf is not None and sf.get("frameDuration") else Fraction(1, 25)
    fps = float(1 / fd) if fd else 25.0
    b = _Builder(round(fps, 3))
    spine = seq.find("spine")
    if spine is None:
        raise ExchangeError("The sequence has no storyline")
    # audio tracks: A1 the storyline's sound, then one per lane below it (−1 → A2 …), then the sound of clips
    # connected above (lane +1 → the next one …)
    below = max([-int(e.get("lane")) for e in seq.iter() if re.fullmatch(r"-\d+", e.get("lane") or "")] or [0])

    def place(el, at: Fraction, lane: int):
        """A clip element at timeline time `at` on lane (0 = the storyline, +n above, −n below)."""
        tag = el.tag
        dur = _ftime(el.get("duration"))
        start = _ftime(el.get("start"))
        made = []
        if tag in ("asset-clip", "clip", "video", "audio", "mc-clip", "ref-clip"):
            ref = el.get("ref")
            if tag == "clip":
                inner = el.find("video") if el.find("video") is not None else el.find("audio")
                ref = inner.get("ref") if inner is not None else None
                if inner is not None and inner.get("start"):
                    start = start or _ftime(inner.get("start"))
            if tag in ("mc-clip", "ref-clip"):
                b.note("Multicam and compound clips were left out")
            elif ref in assets:
                a, src = assets[ref]
                if src and not os.path.isabs(src):
                    src = os.path.normpath(os.path.join(base, src))
                has_v = a.get("hasVideo", "1") == "1" and tag != "audio"
                has_a = a.get("hasAudio", "0") == "1" and tag != "video"
                a_start = _ftime(a.get("start"))
                inp = float(start - a_start) if start else 0.0
                adur = float(_ftime(a.get("duration")))
                if lane >= 0 and has_v:
                    m = b.media(src, "video", adur, el.get("name") or a.get("name") or "")
                    made.append(b.clip(m, b.track("video", lane), float(at), max(0.0, inp), float(dur)))
                    if has_a and (m.has_audio or not os.path.isfile(src)):
                        made.append(b.clip(m, b.track("audio", 0 if lane == 0 else below + lane), float(at),
                                           max(0.0, inp), float(dur)))
                elif has_a:
                    m = b.media(src, "audio" if not has_v else "video", adur, el.get("name") or a.get("name") or "")
                    made.append(b.clip(m, b.track("audio", abs(lane) if lane < 0 else below + lane), float(at),
                                       max(0.0, inp), float(dur)))
                b.link_pairs([made])
            vol = el.find("adjust-volume")
            if vol is not None and vol.get("amount"):
                try:
                    g = float(vol.get("amount").replace("dB", ""))
                    for c in made:
                        if c is not None and b.kind(c) == "audio":
                            c.gain_db = g
                except ValueError:
                    pass
            if el.find("timeMap") is not None:
                b.note("Speed changes (time maps) were left out – set the speed again")
            if any(ch.tag == "filter-video" for ch in el):
                b.note("Final Cut / Resolve effects were left out")
        elif tag == "title":
            gm = b.p.gen_media("title")
            text = "".join(t.text or "" for t in el.iter("text-style")) or el.get("name") or "Title"
            b.clip(gm, b.track("video", max(1, lane)), float(at), 0.0, float(dur), gen={"text": text})
        # connected clips inside: their offset is in this clip's own time
        for ch in el:
            if ch.get("lane") is not None and ch.tag in ("asset-clip", "clip", "title", "video", "audio", "gap"):
                try:
                    ln = int(ch.get("lane"))
                except ValueError:
                    continue
                place(ch, at + (_ftime(ch.get("offset")) - start), ln)
        return made

    last = None
    pending_trans = None
    for el in spine:
        off = _ftime(el.get("offset"))
        if el.tag == "transition":
            pending_trans = float(_ftime(el.get("duration")))
            continue
        made = place(el, off, 0)
        if pending_trans and made:
            for c in made:
                if c is not None:
                    c.trans = ve.clean_trans({"type": "crossfade" if b.kind(c) == "audio" else "dissolve",
                                              "dur": pending_trans}, audio=b.kind(c) == "audio")
        pending_trans = None
        last = el
    del last
    w = int(sf.get("width") or 0) if sf is not None else 0
    h = int(sf.get("height") or 0) if sf is not None else 0
    p = b.finish(w, h)
    _clean(p)
    return p, b.notes


# ------------------------------------------------------------------ CMX 3600 EDL
_EDL = re.compile(r"^\s*(\d{1,6})\s+(\S+)\s+(\S+)\s+(C|D|W\d{3}|K\w*)\s+(?:(\d+)\s+)?"
                  r"(\d\d[:;]\d\d[:;]\d\d[:;]\d\d)\s+(\d\d[:;]\d\d[:;]\d\d[:;]\d\d)\s+"
                  r"(\d\d[:;]\d\d[:;]\d\d[:;]\d\d)\s+(\d\d[:;]\d\d[:;]\d\d[:;]\d\d)")


def _tc(tc: str, fps: float) -> float:
    h, m, s, f = (int(x) for x in re.split(r"[:;]", tc))
    nominal = int(round(fps))
    frames = ((h * 60 + m) * 60 + s) * nominal + f
    if ";" in tc and nominal in (30, 60):                 # drop-frame: two (four) numbers skipped each minute
        drop = 2 if nominal == 30 else 4
        mins = h * 60 + m
        frames -= drop * (mins - mins // 10)
    return frames / fps


def _find_file(name: str, folders: list[str]) -> str:
    if not name:
        return ""
    want = os.path.basename(name).lower()
    stem = os.path.splitext(want)[0]
    for d in folders:
        if not os.path.isdir(d):
            continue
        for root_, _dirs, fs in os.walk(d):
            for f in fs:
                fl = f.lower()
                if fl == want or (os.path.splitext(fl)[0] == stem and
                                  os.path.splitext(fl)[1] in ve.VIDEO_EXTS | ve.AUDIO_EXTS | ve.IMAGE_EXTS):
                    return os.path.join(root_, f)
            if root_.count(os.sep) - d.count(os.sep) > 3:
                _dirs[:] = []
    return ""


def import_edl(path: str, fps: float = 0.0, folders: list[str] | None = None) -> tuple[ve.Project, list[str]]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise ExchangeError(str(e)) from None
    events = []
    cur = None
    for ln in lines:
        m = _EDL.match(ln)
        if m:
            cur = {"n": m.group(1), "reel": m.group(2), "track": m.group(3).upper(), "kind": m.group(4),
                   "tdur": int(m.group(5) or 0), "tc": m.group(6, 7, 8, 9), "name": ""}
            events.append(cur)
            continue
        cm = re.match(r"^\*\s*(?:FROM CLIP NAME|SOURCE FILE)\s*:\s*(.+?)\s*$", ln, re.I)
        if cm and cur is not None and not cur["name"]:
            cur["name"] = cm.group(1)
    if not events:
        raise ExchangeError("No edit events were found – not a CMX 3600 EDL")
    folders = (folders or []) + [os.path.dirname(os.path.abspath(path))]
    found = {}
    for e in events:
        key = e["name"] or e["reel"]
        if key not in found:
            found[key] = _find_file(key, folders)
    if not fps:
        fps = 25.0
        for f in found.values():
            if f:
                try:
                    pm = ve.probe(f)
                    if pm.fps and 5 <= pm.fps <= 120:
                        fps = round(pm.fps, 3)
                        break
                except Exception:  # noqa: BLE001
                    pass
    b = _Builder(fps)
    rec0 = min(_tc(e["tc"][2], fps) for e in events)
    prev_by_track: dict[str, ve.Clip] = {}
    for e in events:
        si, so, ri, ro = (_tc(x, fps) for x in e["tc"])
        if ro <= ri:
            continue
        key = e["name"] or e["reel"]
        src = found.get(key, "")
        if e["reel"].upper() in ("BL", "BLACK"):
            continue
        tr = e["track"]
        want_v = "V" in tr or tr == "B"
        want_a = "A" in tr
        kinds = (["video"] if want_v else []) + (["audio"] if want_a else [])
        if not src:
            b.note(f"Not found next to the EDL: {key} – use Find missing files")
        group = []
        for kind in kinds:
            idx = 0
            if kind == "audio":
                am = re.search(r"A(\d)", tr.replace("AA", "A1"))
                idx = (int(am.group(1)) - 1) if am else 0
            m = b.media(src, "video" if want_v else "audio", 0.0, key)
            c = b.clip(m, b.track(kind, idx), ri - rec0, si, ro - ri)
            if c is None:
                continue
            if e["kind"] == "D" and e["tdur"]:
                c.trans = ve.clean_trans({"type": "crossfade" if kind == "audio" else "dissolve",
                                          "dur": e["tdur"] / fps}, audio=kind == "audio")
            elif e["kind"].startswith("W"):
                c.trans = ve.clean_trans({"type": "wipe", "dur": max(1, e["tdur"]) / fps}, audio=kind == "audio")
            group.append(c)
            prev_by_track[f"{kind}{idx}"] = c
        b.link_pairs([group])
    p = b.finish()
    _clean(p)
    return p, b.notes


def import_timeline(path: str) -> tuple[ve.Project, list[str]]:
    """Any of the four, by the file's ending (and its contents for .xml)."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".otio":
        return import_otio(path)
    if ext == ".fcpxml":
        return import_fcpxml(path)
    if ext == ".edl":
        return import_edl(path)
    if ext == ".xml":
        with open(path, "rb") as f:
            head = f.read(4096).decode("utf-8", "replace")
        if "<fcpxml" in head:
            return import_fcpxml(path)
        return import_xmeml(path)
    raise ExchangeError("Choose an .otio, .xml, .fcpxml or .edl file")


# ------------------------------------------------------------------ missing files
def find_missing(p: ve.Project, folder: str, stop=None, limit: int = 200000) -> dict[str, str]:
    """For each file of the project that isn't where it was: the same file name somewhere in `folder` (and below)
    – {media id: new path}. Of several with that name, the one whose length matches."""
    want: dict[str, list[ve.Media]] = {}
    for m in p.missing():
        want.setdefault(os.path.basename(m.path.replace("\\", "/")).lower(), []).append(m)
    if not want:
        return {}
    cands: dict[str, list[str]] = {}
    n = 0
    for root_, _dirs, fs in os.walk(folder):
        if stop is not None and stop.is_set():
            break
        for f in fs:
            n += 1
            if f.lower() in want:
                cands.setdefault(f.lower(), []).append(os.path.join(root_, f))
        if n > limit:
            break
    out = {}
    for name, ms in want.items():
        paths = cands.get(name) or []
        for m in ms:
            if not paths:
                continue
            best = paths[0]
            if len(paths) > 1 and m.duration > 0:
                for cand in paths:
                    try:
                        if abs(ve.probe(cand).duration - m.duration) < 0.5:
                            best = cand
                            break
                    except Exception:  # noqa: BLE001
                        pass
            out[m.id] = best
    return out


def relink(p: ve.Project, mapping: dict[str, str]) -> int:
    """Point these files to their new places (read again: an imported placeholder gets its real size and length)."""
    n = 0
    for mid, path in mapping.items():
        m = p.media.get(mid)
        if m is None or not os.path.isfile(path):
            continue
        try:
            fresh = ve.probe(path)
        except Exception:  # noqa: BLE001
            m.path = path
            n += 1
            continue
        for k in ("path", "kind", "duration", "width", "height", "fps", "has_audio", "has_video", "rotate"):
            setattr(m, k, getattr(fresh, k))
        n += 1
    return n


# ------------------------------------------------------------------ packing a project with its files
def archive(p: ve.Project, folder: str, name: str, progress=None, stop=None) -> tuple[str, list[str]]:
    """Copy the project's files (and colour LUTs) into folder/Media (folder/LUTs) and save the project there, its
    clips pointing to the copies – a folder that opens on any PC. Returns (project path, notes)."""
    notes: list[str] = []
    q = p.copy()
    media_dir = os.path.join(folder, "Media")
    os.makedirs(media_dir, exist_ok=True)
    used = {c.media for c in q.clips}
    todo = [m for m in q.media.values() if not m.generated and m.id in used]
    graded = [g for g in [*(c.grade for c in q.clips), *q.grades.values()] if g and g.get("lut")]
    luts = sorted({g["lut"] for g in graded})
    total = sum(os.path.getsize(m.path) for m in todo if os.path.isfile(m.path)) + \
        sum(os.path.getsize(f) for f in luts if os.path.isfile(f))
    done = 0
    names: set[str] = set()

    def target(d: str, src: str) -> str:
        base, ext = os.path.splitext(os.path.basename(src))
        cand, k = base + ext, 2
        while cand.lower() in names:
            cand, k = f"{base} ({k}){ext}", k + 1
        names.add(cand.lower())
        return os.path.join(d, cand)

    def copy_file(src: str, dst: str):
        nonlocal done
        with open(src, "rb") as fi, open(dst + ".part", "wb") as fo:
            while True:
                if stop is not None and stop.is_set():
                    fo.close()
                    os.remove(dst + ".part")
                    raise InterruptedError("Stopped")
                chunk = fi.read(4 * 1024 * 1024)
                if not chunk:
                    break
                fo.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done / total)
        shutil.copystat(src, dst + ".part")
        os.replace(dst + ".part", dst)

    for m in todo:
        if not os.path.isfile(m.path):
            notes.append(f"Not copied (missing): {m.path}")
            continue
        dst = target(media_dir, m.path)
        copy_file(m.path, dst)
        m.path = dst
    if luts:
        lut_dir = os.path.join(folder, "LUTs")
        os.makedirs(lut_dir, exist_ok=True)
        moved = {}
        for f in luts:
            if os.path.isfile(f):
                dst = target(lut_dir, f)
                copy_file(f, dst)
                moved[f] = dst
            else:
                notes.append(f"Not copied (missing): {f}")
        for g in graded:
            g["lut"] = moved.get(g["lut"], g["lut"])
    q.media = {k: v for k, v in q.media.items() if v.generated or k in used}
    safe = re.sub(r'[<>:"/\\|?*]', "_", name or "Project").strip() or "Project"
    out = ve.save(q, os.path.join(folder, safe + ".udpvideo"))
    return out, notes
