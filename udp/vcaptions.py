"""Captions that belong to the video (30 Dec 2026; the owner's friends: "captions don't follow the video").

Each caption remembers which moment of which file it says (`Clip.gen["of"]`: the file, from – to, each word's time, all in the
file's own seconds). After every change of the timeline `follow()` puts it where that moment is now: so it goes along when the
video is moved, trimmed, cut, sped up, slowed down or played as a ramp, and leaves with it. A caption moved or trimmed by hand
keeps its new place – from then on it belongs to the moment it stands on. Captions whose moment was cut out wait in
`Project.waiting` and come back when the cut is opened again (as long as that file is on the timeline at all).

Where words may stand on a tall video (`SAFE`): the margins the apps ask for – Meta 14 % / 35 % / 6 %, YouTube 288 / 672 / 48 and
192 px of 1080 × 1920; the stricter of each. Looked up 30 Dec 2026: adwave.com/tools/safe-zones (from Google's and Meta's
diagrams), strikesocial.com, socialync.io/tools/safe-zones."""
from __future__ import annotations

EPS = 1e-4
LEAST = 0.12                 # seconds: less than this left of a caption – it goes
SAFE = {"top": 0.15, "bottom": 0.35, "left": 0.06, "right": 0.06, "buttons": 0.18}


def tall(w: float, h: float) -> bool:
    return h > 1.5 * w


def captions(p) -> list:
    tr = p.subtitles_track()
    return [c for c in p.clips if tr is not None and c.track == tr.id and p.media_of(c).kind == "title"]


# ------------------------------------------------------------------ where a moment of a file is
class _Index:
    """The clips of a project by file and second of that file (500 captions and 300 cuts are looked up in a moment)."""

    def __init__(self, p):
        kinds = {t.id: t.kind for t in p.tracks}
        self.by: dict = {}
        self.has: set = set()
        for c in p.clips:
            if p.media_of(c).generated:
                continue
            kind = kinds.get(c.track)
            self.has.add((c.media, kind))
            for s in range(int(c.inp), int(c.inp + c.span()) + 1):
                self.by.setdefault((c.media, kind, s), []).append(c)

    def pieces(self, media: str, kind: str, a: float, b: float) -> list:
        if (media, kind) not in self.has:
            kind = "audio" if kind == "video" else "video"
        got = {}
        for s in range(int(a), int(b) + 1):
            for c in self.by.get((media, kind, s), ()):
                got[c.id] = c
        return list(got.values())


def _when(c, f: float) -> float:
    """File time f on the timeline (a speed ramp exactly, not by its average)."""
    if not c.ramp:
        return c.tl_time(f)
    lo, hi = c.start, c.end
    for _ in range(40):
        mid = (lo + hi) / 2
        if (c.src(mid) < f) != c.reverse:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def place(at: _Index, of: dict, near: float) -> tuple[float, float, list] | None:
    """(start, end, the pieces used) of this moment on the timeline, or None when it isn't there. A moment cut in two whose
    halves stand together is one; used twice, the one nearest to `near`."""
    a, b = of["a"], of["b"]
    parts = []
    for c in at.pieces(of["m"], of.get("k", "video"), a, b):
        lo, hi = max(a, c.inp), min(b, c.inp + c.span())
        if hi - lo > EPS:
            t0, t1 = sorted((_when(c, lo), _when(c, hi)))
            parts.append((t0, t1, hi - lo, c))
    groups: list[list] = []
    for part in sorted(parts, key=lambda x: x[0]):
        if groups and part[0] - groups[-1][-1][1] <= 0.05:
            groups[-1].append(part)
        else:
            groups.append([part])
    if not groups:
        return None
    best = max(groups, key=lambda g: (round(sum(x[2] for x in g), 2), -abs(g[0][0] - near)))
    said = sum(x[2] for x in best)
    if said < min(LEAST, 0.9 * (b - a)) or said < 0.25 * (b - a):
        return None
    return best[0][0], max(x[1] for x in best), [x[3] for x in best]


def _words(of: dict, used: list, start: float, dur: float, old: list) -> list | None:
    """Each word's time from the caption's start – the words of a part cut out are said at the cut."""
    times = of.get("w") or []
    if not old or len(times) != len(old):
        return None
    out, last = [], 0.0
    for (fa, fb), w in zip(times, old):
        hit = next((c for c in used if c.inp - EPS <= (fa + fb) / 2 <= c.inp + c.span() + EPS), None)
        if hit is None:
            x = y = last
        else:
            x, y = sorted((_when(hit, max(hit.inp, fa)), _when(hit, min(hit.inp + hit.span(), fb))))
            x, y = x - start, y - start
        x, y = max(0.0, min(dur, x)), max(0.0, min(dur, y))
        out.append([round(x, 3), round(max(x, y), 3), w[2]])
        last = max(last, y)
    return out


# ------------------------------------------------------------------ tying and untying
def _spoken_by(p, t: float):
    """The clip a caption at time t speaks for: a video with sound, else a sound, else a picture that runs."""
    kinds = {x.id: x for x in p.tracks}
    best = None
    for c in p.clips:
        m, tr = p.media_of(c), kinds[c.track]
        if m.generated or m.kind == "image" or not c.start - EPS <= t < c.end:
            continue
        music = tr.kind == "audio" and not c.link
        rank = (0 if tr.kind == "video" and m.has_audio else 1 if tr.kind == "audio" and not music else 2 if music else 3)
        if best is None or rank < best[0]:
            best = (rank, c, tr.kind)
    return best[1:] if best else None


def tie(p, c) -> bool:
    """The caption belongs to what is under it now."""
    got = _spoken_by(p, c.start + c.dur / 2) or _spoken_by(p, c.start + EPS)
    if got is None:
        c.gen.pop("of", None)
        return False
    v, kind = got
    at = lambda t: v.src(min(max(t, v.start), v.end))                  # noqa: E731
    a, b = sorted((at(c.start), at(c.end)))
    # (what sticks out over the clip's ends belongs to it too – the caption keeps its whole length)
    r = max(1e-6, v.rate())
    before, after = max(0.0, v.start - c.start) * r, max(0.0, c.end - v.end) * r
    if v.reverse:
        before, after = after, before
    of = {"m": v.media, "k": kind, "a": round(a, 4), "b": round(b, 4)}
    if before > 0.02 or after > 0.02:
        of["out"] = [round(before, 4), round(after, 4)]
    ws = c.gen.get("words") or []
    if ws:
        of["w"] = [[round(x, 4) for x in sorted((at(c.start + float(w[0])), at(c.start + float(w[1]))))] for w in ws]
    c.gen["of"] = of
    return True


def tie_all(p, ids=None) -> int:
    """Old projects, or after "Captions follow the video" was off. Returns how many follow now."""
    return sum(tie(p, c) for c in captions(p) if ids is None or c.id in ids)


def untie(p, ids=None) -> None:
    for c in captions(p):
        if ids is None or c.id in ids:
            c.gen.pop("of", None)


def tied(p) -> tuple[int, int]:
    caps = captions(p)
    return sum(1 for c in caps if c.gen.get("of")), len(caps)


# ------------------------------------------------------------------ after a change
def _same(x, y) -> bool:
    if x is None or y is None:
        return x is y
    return abs(x[0] - y[0]) < 1e-3 and abs(x[1] - y[1]) < 1e-3


def _marks(p) -> list:
    return [(c.id, c.track, c.start, c.dur, c.inp, c.speed, c.reverse, c.ramp) for c in p.clips]


def _want(at: _Index, c, of) -> tuple | None:
    got = place(at, of, c.start)
    if got is None:
        return None
    a, b, used = got
    out = of.get("out")
    if out:
        r = max(1e-6, used[0].rate())
        a, b = max(0.0, a - out[0] / r), b + out[1] / r
    return a, b, used


def follow(p, before) -> int:
    """`p` was `before` until now: its captions put where their moments are. Returns how many moved, went or came back."""
    tr = p.subtitles_track()
    waiting = list(getattr(p, "waiting", None) or [])
    if tr is None or tr.locked:
        return 0
    caps = captions(p)
    if not waiting and not any(c.gen.get("of") for c in caps):
        return 0
    if _marks(p) == _marks(before):                        # (a colour, a sound, a word: nothing moved)
        return 0
    now, then = _Index(p), _Index(before)
    was = {c.id: c for c in before.clips}
    f = p.frame()
    n = 0
    gone = set()
    for c in caps:
        of = c.gen.get("of")
        if not of:
            continue
        old = was.get(c.id)
        want = _want(now, c, of)
        stood = _want(then, old, old.gen["of"]) if old is not None and old.gen.get("of") else None
        by_hand = old is None or abs(c.start - old.start) > f / 2 or abs(c.dur - old.dur) > f / 2
        if old is not None and _same(want, stood):
            if by_hand:                                    # (moved or trimmed itself: it belongs to that place now)
                tie(p, c)
            continue
        if old is None:
            if want is None or abs(want[0] - c.start) > f or abs(want[1] - c.end) > f:
                tie(p, c)                                  # (new: pasted, cut in two … – where it was put is right)
            continue
        n += 1
        if want is None:
            gone.add(c.id)
            waiting.append(c)
            continue
        _put(p, c, want, f)
    p.clips = [c for c in p.clips if c.id not in gone]
    here = {c.media for c in p.clips}
    still = []
    for c in waiting:
        if c.id in gone:
            if c.gen["of"]["m"] in here:
                still.append(c)
            continue
        if c.gen["of"]["m"] not in here:                   # (its file left the timeline: so do its captions, for good)
            continue
        want = _want(now, c, c.gen["of"])
        if want is None:
            still.append(c)
            continue
        c.track = tr.id
        _put(p, c, want, f)
        p.clips.append(c)
        n += 1
    p.waiting = still
    if n:
        _tidy(p, tr.id, f)
    return n


def _put(p, c, want, f: float) -> None:
    a, b, used = want
    c.start = p.q(max(0.0, a))
    c.dur = max(f, p.q(b - c.start))
    ws = _words(c.gen["of"], used, c.start, c.dur, c.gen.get("words") or [])
    if ws is not None:
        c.gen["words"] = ws


def _tidy(p, tid: str, f: float) -> None:
    """No two captions at the same moment: the earlier one ends where the next begins."""
    on = p.on_track(tid)
    on.sort(key=lambda c: (c.start, c.end))
    lost = set()
    last = None
    for c in on:
        if last is not None and last.end > c.start + 1e-6:
            if c.start - last.start < f - 1e-6:
                lost.add(last.id)
            else:
                last.dur = p.q(c.start - last.start)
        last = c
    if lost:
        p.clips = [c for c in p.clips if c.id not in lost]
