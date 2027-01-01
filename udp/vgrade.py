"""Colour for the video editor (Phase 55): a clip's grade – exposure, white balance, lift / gamma / gain (each a
master value and a colour push from a wheel), contrast, saturation, curves (master, red, green, blue), a built-in look
or a .cube LUT – applied by the compositor to every frame it paints (so the monitor and the export agree).

The whole grade – the per-channel steps (as 256-step curves), saturation and the look / LUT – is baked once into one
128 × 128 × 128 colour table (7 bits a channel, at most one step of 255 off), so a frame costs one table lookup per
pixel whatever the grade. The grade is a small dict on the clip (`Clip.grade`); missing keys take the defaults
below.

Phase 90 – colour that looks finished (ideas from OpenShot 4.0's Color Grade: highlights / shadows, vibrance, a
skin-tone line on the vectorscope): **highlights** and **shadows** (each moves its part of the range, the other
stays), **vibrance** (more colour where there is little, skin kept), lights that **roll off** instead of burning (a
soft shoulder whenever the grade would push past white), **skin protected** from a look's colour shift, new
**looks** made for this app (Natural, Warm film, Golden hour, Moody, Clean & bright, Vintage, Rich black & white …
the older ones kept for saved projects) and **match to a clip** (`match_grade`: one clip's colours brought to
another's, as an ordinary lift / gain the wheels show)."""
from __future__ import annotations

import json
import logging
import math
import os
from collections import OrderedDict

log = logging.getLogger(__name__)

DEFAULTS = {"exposure": 0.0, "temperature": 0.0, "tint": 0.0, "contrast": 0.0, "saturation": 1.0,
            "highlights": 0.0, "shadows": 0.0, "vibrance": 0.0,
            "lift": [0.0, 0.0, 0.0, 0.0], "gamma": [0.0, 0.0, 0.0, 0.0], "gain": [0.0, 0.0, 0.0, 0.0],
            "curves": {}, "ones": [], "look": "", "lut": "", "lut_mix": 1.0}
RANGES = {"exposure": (-4.0, 4.0), "temperature": (-1.0, 1.0), "tint": (-1.0, 1.0), "contrast": (-1.0, 1.0),
          "saturation": (0.0, 3.0), "lut_mix": (0.0, 1.0), "highlights": (-1.0, 1.0), "shadows": (-1.0, 1.0),
          "vibrance": (-1.0, 1.0)}
LOOKS = {"": "None", "natural": "Natural", "warm_film": "Warm film", "golden": "Golden hour",
         "teal_orange": "Teal and orange", "moody": "Moody", "clean": "Clean & bright", "vintage": "Vintage",
         "rich_bw": "Rich black & white", "faded": "Faded film", "punchy": "Punchy", "cool": "Cool", "warm": "Warm",
         "bw": "Black and white", "sepia": "Sepia", "night": "Night blue"}
MONO_LOOKS = {"bw", "rich_bw", "sepia", "night"}       # (no skin to protect: the colour is gone)
GRID = 128                               # the colour table: 128 steps a channel (7 bits)
MAX_CUBE = 129                           # the largest .cube grid read (129³ ≈ 2.1 M lines)
_cubes: OrderedDict = OrderedDict()      # LUT file -> its cube
_tables: OrderedDict = OrderedDict()     # grade -> packed colour table (128³ uint32, 0xRRGGBB)


def look(grade: dict | None) -> dict:
    out = json.loads(json.dumps(DEFAULTS))
    for k, v in (grade or {}).items():
        if k in out:
            out[k] = v
    return out


def is_neutral(grade: dict | None) -> bool:
    if grade and "steps" in grade:
        return all(is_neutral(g) for g in grade["steps"])
    g = look(grade)
    return g == look({})


def chain(*grades) -> dict:
    """Grades one after the other (the clip's, its group's, the whole film's – 30 Dec 2026) as one: baked together into
    the one colour table, so a frame costs the same however many there are. One alone stays what it is."""
    used = [g for g in grades if g]
    return used[0] if len(used) == 1 else {"steps": used} if used else {}


def _np():
    import numpy as np
    return np


# ------------------------------------------------------------------ the per-channel part
def _pchip(points, xs):
    """A smooth curve through the points that never overshoots (monotone cubic, Fritsch–Carlson)."""
    np = _np()
    pts = sorted((min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y)))) for x, y in points)
    clean = []
    for x, y in pts:                                  # (one point per x)
        if clean and abs(clean[-1][0] - x) < 1e-6:
            clean[-1] = (x, y)
        else:
            clean.append((x, y))
    if len(clean) < 2:
        return xs.copy()
    x = np.array([p[0] for p in clean])
    y = np.array([p[1] for p in clean])
    h = np.diff(x)
    d = np.diff(y) / np.where(h == 0, 1e-9, h)
    m = np.zeros_like(y)
    m[0], m[-1] = d[0], d[-1]
    for i in range(1, len(y) - 1):
        if d[i - 1] * d[i] <= 0:
            m[i] = 0.0
        else:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])
    out = np.interp(xs, x, y)                          # (outside the points: flat)
    for i in range(len(h)):
        sel = (xs >= x[i]) & (xs <= x[i + 1])
        if not sel.any() or h[i] <= 0:
            continue
        t = (xs[sel] - x[i]) / h[i]
        h00, h10 = 2 * t ** 3 - 3 * t ** 2 + 1, t ** 3 - 2 * t ** 2 + t
        h01, h11 = -2 * t ** 3 + 3 * t ** 2, t ** 3 - t ** 2
        out[sel] = h00 * y[i] + h10 * h[i] * m[i] + h01 * y[i + 1] + h11 * h[i] * m[i + 1]
    return np.clip(out, 0.0, 1.0)


def channel_tables(grade: dict):
    """Three 256-step tables (red, green, blue) for everything that works channel by channel."""
    np = _np()
    g = look(grade)
    x = np.linspace(0.0, 1.0, 256)
    out = []
    temp, tint = float(g["temperature"]), float(g["tint"])
    wb = [1 + 0.22 * temp, 1 - 0.18 * tint, 1 - 0.22 * temp]          # red warmer, green / magenta, blue cooler
    lift, gam, gain = g["lift"], g["gamma"], g["gain"]
    for ch in range(3):
        v = x * (2.0 ** float(g["exposure"])) * wb[ch]
        lf = float(lift[0]) + float(lift[ch + 1])
        gn = 1.0 + float(gain[0]) + float(gain[ch + 1])
        gm = 2.0 ** -(float(gam[0]) + float(gam[ch + 1]))              # (positive gamma = brighter mids)
        v = gn * (v + lf * (1.0 - v))
        v = np.clip(v, 0.0, None) ** gm
        c = float(g["contrast"])
        if abs(c) > 1e-6:
            v = (v - 0.5) * (1.0 + c) + 0.5
        v = tones(v, float(g["highlights"]), float(g["shadows"]))
        v = roll_off(np.clip(v, 0.0, None))
        v = np.clip(v, 0.0, 1.0)
        curves = g["curves"] or {}
        if curves.get("m"):
            v = _pchip(curves["m"], v)
        key = "rgb"[ch]
        if curves.get(key):
            v = _pchip(curves[key], v)
        out.append(np.clip(np.round(v * 255.0), 0, 255).astype(np.uint8))
    return out


def tones(v, highlights: float, shadows: float):
    """Highlights and shadows: each a smooth bump over its part of the range (the lights around 70 %, the darks
    around 30 %), so the other part hardly moves and the order of brightness never flips."""
    np = _np()
    if abs(highlights) < 1e-6 and abs(shadows) < 1e-6:
        return v
    x = np.clip(v, 0.0, 1.0)
    ws = x * (1.0 - x) ** 2 * 3.4                       # (largest at a third)
    wh = x ** 2 * (1.0 - x) * 3.4                       # (largest at two thirds)
    return v + 0.22 * shadows * ws + 0.22 * highlights * wh


def roll_off(v, knee: float = 0.8):
    """Lights that would pass white are bent down softly from `knee` up (a rational shoulder: smooth at the knee,
    the brightest value lands on white) – they keep their shape instead of burning to a flat patch. Nothing changes
    when nothing passes white."""
    np = _np()
    top = float(np.max(v)) if np.size(v) else 0.0
    if top <= 1.0 + 1e-6:
        return v
    span = top - knee
    c = (span / (1.0 - knee) - 1.0) / span
    over = np.clip(v - knee, 0.0, None)
    return np.where(v > knee, knee + over / (1.0 + over * c), v)


# ------------------------------------------------------------------ looks, LUTs and the colour table
def _luma(r, g, b):
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def skin(r, g, b):
    """How much a colour is like skin (0–1): warm hues between red and yellow, neither grey nor neon – every skin
    tone, light to dark, lies there (it is the line marked on the vectorscope)."""
    np = _np()
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    chroma = mx - mn
    hue = np.where((r >= g) & (g >= b) & (chroma > 1e-4), (g - b) / np.maximum(chroma, 1e-4) * 60.0, -100.0)
    w_hue = np.clip(1.0 - np.abs(hue - 26.0) / 24.0, 0.0, 1.0)
    sat = chroma / np.maximum(mx, 1e-4)
    w_sat = np.clip((sat - 0.08) / 0.12, 0.0, 1.0) * np.clip((0.75 - sat) / 0.2, 0.0, 1.0)
    w_lum = np.clip((mx - 0.08) / 0.12, 0.0, 1.0)
    return w_hue * w_sat * w_lum


def _s_curve(c, amount):
    np = _np()
    return c + amount * (c - 0.5) * (1 - np.abs(2 * c - 1))


def _sat(r, g, b, k):
    y = _luma(r, g, b)
    return tuple(y + (c - y) * k for c in (r, g, b))


def _look_rgb(name: str, r, g, b):
    np = _np()
    y = _luma(r, g, b)
    if name == "warm":
        r, g, b = r * 1.08 + 0.02, g * 1.02, b * 0.88
    elif name == "cool":
        r, g, b = r * 0.9, g * 1.0, b * 1.1 + 0.02
    elif name == "teal_orange":                          # shadows to teal, highlights / skin to orange
        s = np.clip((y - 0.5) * 2, -1, 1)
        r = r + 0.08 * s
        g = g + 0.02 * s - 0.01
        b = b - 0.1 * s
        y2 = _luma(r, g, b)
        r, g, b = (y2 + (c - y2) * 1.15 for c in (r, g, b))
    elif name == "bw":
        v = np.clip((y - 0.5) * 1.15 + 0.5, 0, 1)
        r = g = b = v
    elif name == "faded":
        r, g, b = (0.08 + c * 0.84 for c in (y + (r - y) * 0.75, y + (g - y) * 0.75, y + (b - y) * 0.75))
        b = b + 0.02
    elif name == "punchy":
        def s_curve(c):
            return c + 0.35 * (c - 0.5) * (1 - np.abs(2 * c - 1))
        r, g, b = s_curve(r), s_curve(g), s_curve(b)
        y2 = _luma(r, g, b)
        r, g, b = (y2 + (c - y2) * 1.3 for c in (r, g, b))
    elif name == "sepia":
        r, g, b = y * 1.07 + 0.04, y * 0.95 + 0.02, y * 0.75
    elif name == "night":
        r, g, b = y * 0.55 + r * 0.1, y * 0.7 + g * 0.1, y * 0.9 + b * 0.25
    # Phase 90 – the new looks: gentle, film-like, the lights rolled off (no hard clipping), the skin kept
    elif name == "natural":                              # (a touch of contrast and colour – just finished)
        r, g, b = (_s_curve(c, 0.12) for c in (r, g, b))
        r, g, b = _sat(r * 1.01, g, b * 0.99, 1.08)
    elif name == "warm_film":                           # (lifted blacks, warm mids, soft lights)
        r, g, b = (0.035 + c * 0.94 for c in (r, g, b))
        r, g, b = r * 1.05 + 0.01, g * 1.01, b * 0.9
        r, g, b = (_s_curve(c, 0.1) for c in (r, g, b))
        r, g, b = _sat(r, g, b, 0.92)
    elif name == "golden":                              # (late-afternoon sun: warm lights, a little teal below)
        r = r + 0.07 * y
        g = g + 0.03 * y
        b = b - 0.07 * y + 0.025 * (1 - y)
        r, g, b = _sat(r, g, b, 1.06)
    elif name == "moody":                               # (darker, quieter colour, cool shadows)
        r, g, b = (np.clip(c, 0, None) ** 1.15 for c in (r, g, b))
        sh = np.clip(1 - y * 2, 0, 1)
        r, g, b = r - 0.02 * sh, g + 0.005 * sh, b + 0.03 * sh
        r, g, b = _sat(r, g, b, 0.72)
        r, g, b = (_s_curve(c, 0.15) for c in (r, g, b))
    elif name == "clean":                               # (bright and fresh: open mids, clear colour)
        r, g, b = (np.clip(c, 0, None) ** 0.88 for c in (r, g, b))
        r, g, b = r * 0.99, g, b * 1.015
        r, g, b = _sat(r, g, b, 1.1)
    elif name == "vintage":                             # (faded blacks, creamy lights, a green-yellow cast)
        r, g, b = (0.06 + c * 0.86 for c in (r, g, b))
        r, g, b = r * 1.03, g * 1.02 + 0.01, b * 0.86 + 0.02
        r, g, b = _sat(r, g, b, 0.78)
    elif name == "rich_bw":                             # (black and white with depth: a red-filter mix, contrast)
        v = 0.36 * r + 0.56 * g + 0.08 * b
        v = _s_curve(np.clip(v, 0, 1), 0.3)
        r = g = b = 0.015 + v * 0.975
    return r, g, b


def read_cube(path: str):
    """A .cube 3D LUT (Adobe / Resolve text format) as an (N, N, N, 3) array indexed [b][g][r] (the file lists red
    fastest). Raises ValueError for anything that isn't one."""
    np = _np()
    size, dmin, dmax, rows = 0, [0.0, 0.0, 0.0], [1.0, 1.0, 1.0], []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            head = line.split()[0].upper()
            if head == "LUT_3D_SIZE":
                size = int(line.split()[1])
                if not 2 <= size <= MAX_CUBE:
                    raise ValueError(f"LUT size {size} not supported (2–{MAX_CUBE})")
            elif head == "DOMAIN_MIN":
                dmin = [float(v) for v in line.split()[1:4]]
            elif head == "DOMAIN_MAX":
                dmax = [float(v) for v in line.split()[1:4]]
            elif head == "LUT_1D_SIZE":
                raise ValueError("a 1D LUT – only 3D LUTs are supported")
            elif head in ("TITLE", "LUT_1D_INPUT_RANGE", "LUT_3D_INPUT_RANGE"):
                continue
            else:
                parts = line.split()
                if len(parts) >= 3:
                    rows.append([float(parts[0]), float(parts[1]), float(parts[2])])
                    if size and len(rows) > size ** 3:
                        raise ValueError("more values than the LUT size says")
    if not size or len(rows) != size ** 3:
        raise ValueError("not a 3D .cube LUT (size or number of values wrong)")
    arr = np.array(rows, dtype=np.float32).reshape(size, size, size, 3)
    lo, hi = np.array(dmin, np.float32), np.array(dmax, np.float32)
    return (arr - lo) / np.where(hi - lo == 0, 1, hi - lo)


def _cube(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_size, st.st_mtime)
    c = _cubes.get(key)
    if c is None:
        try:
            c = read_cube(path)
        except (ValueError, OSError) as e:
            log.info("LUT %s: %s", os.path.basename(path), e)
            return None
        _cubes[key] = c
        while len(_cubes) > 4:
            _cubes.popitem(last=False)
    return c


def _cube_sample(cube, r, g, b):
    """The cube at these colours (trilinear)."""
    np = _np()
    n = cube.shape[0]
    pos = [np.clip(c, 0, 1) * (n - 1) for c in (b, g, r)]       # (cube index order: b, g, r)
    i0 = [np.clip(np.floor(p).astype(np.int32), 0, n - 2) for p in pos]
    fr = [(p - i).astype(np.float32) for p, i in zip(pos, i0)]
    acc = np.zeros((r.size, 3), np.float32)
    for db in (0, 1):
        for dg in (0, 1):
            for dr in (0, 1):
                w = ((fr[0] if db else 1 - fr[0]) * (fr[1] if dg else 1 - fr[1]) * (fr[2] if dr else 1 - fr[2]))
                acc += cube[i0[0] + db, i0[1] + dg, i0[2] + dr] * w[:, None]
    return acc[:, 0], acc[:, 1], acc[:, 2]


def table(grade: dict, keep: bool = True):
    """The grade baked into one colour table: index (r>>1)·128² + (g>>1)·128 + (b>>1) → 0xRRGGBB. None when the
    grade changes nothing. keep=False: not kept among the recent tables (previews made in another thread).
    A grade marked "draft" (a slider that is moving) is baked in 64 steps a channel – an eighth of the work."""
    np = _np()
    steps, grid = [], GRID
    for g in (grade or {}).get("steps") or [grade]:
        if g and g.get("draft"):
            grid = GRID // 2
        g = look(g)
        if g["lut"] and _cube(g["lut"]) is None:        # (a LUT that can't be read: as if there were none)
            g["lut"] = ""
        if not is_neutral(g):
            steps.append(g)
    if not steps:
        return None
    key = f"{grid} {json.dumps(steps, sort_keys=True)}"
    t = _tables.get(key)
    if t is not None:
        if keep:
            _tables.move_to_end(key)
        return t
    r, gr, b = _through(steps, grid=grid)
    pack = (np.clip(np.round(r * 255), 0, 255).astype(np.uint32) << 16) | \
        (np.clip(np.round(gr * 255), 0, 255).astype(np.uint32) << 8) | \
        np.clip(np.round(b * 255), 0, 255).astype(np.uint32)
    if grid != GRID:
        pack = pack.reshape(grid, grid, grid).repeat(2, 0).repeat(2, 1).repeat(2, 2).ravel()
    if keep:
        _tables[key] = pack
        while len(_tables) > 6:
            _tables.popitem(last=False)
    return pack


def _through(steps, until: int | None = None, grid: int = GRID):
    """Every colour of the table through these grades; until: stopped inside that one, where its single colours are
    picked (before its look)."""
    np = _np()
    n = 256 // grid
    levels = np.clip(np.arange(grid) * n + n // 2, 0, 255)        # (each step stands for two of 255)
    rgb = None
    for k, g in enumerate(steps):
        tabs = channel_tables(g)
        if rgb is None:
            rr, gg, bb = (tabs[ch][levels].astype(np.float32) / 255.0 for ch in range(3))
            rgb = (np.repeat(rr, grid * grid), np.tile(np.repeat(gg, grid), grid), np.tile(bb, grid * grid))
        else:
            at = np.arange(256) / 255.0
            rgb = tuple(np.interp(np.clip(c, 0, 1), at, tabs[ch] / 255.0).astype(np.float32) for ch, c in enumerate(rgb))
        rgb = _colour_part(g, *rgb)
        if k == until:
            break
        for one in g["ones"] or []:
            rgb = _one(one, *rgb)
        rgb = _look_part(g, *rgb)
    return rgb


def _colour_part(g: dict, r, gr, b):
    np = _np()
    sat = float(g["saturation"])
    if abs(sat - 1.0) > 1e-3:
        y = _luma(r, gr, b)
        r, gr, b = (y + (c - y) * sat for c in (r, gr, b))
    vib = float(g["vibrance"])
    if abs(vib) > 1e-3:                                   # (Phase 90: more colour where there is little; skin kept)
        mx = np.maximum(np.maximum(r, gr), b)
        mn = np.minimum(np.minimum(r, gr), b)
        cs = (mx - mn) / np.maximum(mx, 1e-4)
        k = 1.0 + vib * (1.0 - np.clip(cs, 0, 1)) ** 2 * (1.0 - 0.6 * skin(r, gr, b)) * (1.0 if vib > 0 else 0.8)
        y = _luma(r, gr, b)
        r, gr, b = (y + (c - y) * k for c in (r, gr, b))
    return r, gr, b


def _look_part(g: dict, r, gr, b):
    np = _np()
    mix = max(0.0, min(1.0, float(g["lut_mix"])))
    if mix > 1e-3 and (g["lut"] or g["look"]):
        cube = _cube(g["lut"]) if g["lut"] else None
        if cube is not None:
            lr, lg, lb = _cube_sample(cube, r, gr, b)
        elif g["look"] in LOOKS and g["look"] and not g["lut"]:
            lr, lg, lb = _look_rgb(g["look"], r, gr, b)
            if g["look"] not in MONO_LOOKS:                # (Phase 90: skin keeps most of its own colour)
                protect = skin(r, gr, b) * 0.55
                ly = _luma(lr, lg, lb)
                oy = _luma(r, gr, b)
                lr, lg, lb = (lc + ((oc - oy + ly) - lc) * protect for lc, oc in ((lr, r), (lg, gr), (lb, b)))
            lr, lg, lb = (roll_off(np.clip(c, 0.0, None)) for c in (lr, lg, lb))
        else:
            lr, lg, lb = r, gr, b
        r, gr, b = (c * (1 - mix) + lc * mix for c, lc in ((r, lr), (gr, lg), (b, lb)))
    return r, gr, b


# ------------------------------------------------------------------ one colour of the picture (30 Dec 2026)
ONE = {"at": 0.0, "sat": 0.3, "wide": 0.25, "colour": 0.0, "stronger": 0.0, "brighter": 0.0, "rgb": [0.5, 0.5, 0.5]}
#      at: its hue in degrees · sat: how strong it was where it was picked · wide 0–1: how far to its neighbours ·
#      colour −1 … 1: turned by up to 60° · stronger, brighter −1 … 1 · rgb: how it looked (the button's colour)


def _hue(r, g, b):
    np = _np()
    mx, mn = np.maximum(np.maximum(r, g), b), np.minimum(np.minimum(r, g), b)
    d = np.maximum(mx - mn, 1e-6)
    h = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) * 60
    return h % 360, (mx - mn) / np.maximum(mx, 1e-4)


def one_weight(one: dict, r, g, b):
    """How much each colour belongs to the picked one (0–1, soft at its edges). Greys never; skin only when skin was
    picked – a pale sky or a red shirt can be changed without the faces."""
    np = _np()
    o = {**ONE, **one}
    h, s = _hue(r, g, b)
    d = np.abs((h - float(o["at"]) + 180) % 360 - 180)
    wide = 8 + 52 * float(o["wide"])                        # (the full part; as much again to fade out)
    w = np.clip(2.0 - d / wide, 0, 1)
    floor = min(0.10, 0.45 * float(o["sat"]))
    w = w * np.clip((s - floor * 0.4) / max(floor, 1e-3), 0, 1)
    w = w * w * (3 - 2 * w)
    if float(skin(*(np.array([c], np.float32) for c in o["rgb"]))[0]) < 0.35:
        w = w * (1 - 0.9 * np.clip(skin(r, g, b) * 1.6, 0, 1))
    return w


def _one(one: dict, r, g, b):
    np = _np()
    o = {**ONE, **one}
    if o.get("show"):                                        # (only while you look: the rest grey)
        w = one_weight(o, r, g, b)
        y = _luma(r, g, b) * 0.55
        return tuple(y + (c - y) * w for c in (r, g, b))
    turn, more, light = (max(-1.0, min(1.0, float(o[k]))) for k in ("colour", "stronger", "brighter"))
    if max(abs(turn), abs(more), abs(light)) < 1e-4:
        return r, g, b
    r, g, b = (np.clip(c, 0, 1) for c in (r, g, b))
    w = one_weight(o, r, g, b)
    y = _luma(r, g, b)
    k = 1 + (more * 1.6 if more > 0 else more) * w
    out = [c - y for c in (r, g, b)]
    if abs(turn) > 1e-4:                                    # (round the grey line, brightness kept)
        a = np.radians(-60.0 * turn) * w
        cos, sin = np.cos(a), np.sin(a) / math.sqrt(3)
        m = sum(out) / 3
        cr, cg, cb = (c - m for c in out)
        out = [c * cos + x * sin for c, x in ((cr, cg - cb), (cg, cb - cr), (cb, cr - cg))]
        ly = _luma(*out)
        out = [c - ly for c in out]
    y2 = np.clip(y * (1 + light * 0.6 * w), 0, 1)
    # (no channel past black or white: the colour is held back there, never clipped into another hue)
    hi, lo = np.maximum(np.maximum(*out[:2]), out[2]) * k, np.minimum(np.minimum(*out[:2]), out[2]) * k
    fit = np.minimum(1, np.minimum((1 - y2) / np.maximum(hi, 1e-6), y2 / np.maximum(-lo, 1e-6)))
    return tuple(y2 + c * k * fit for c in out)


def pick(grades: list, which: int, shown) -> dict | None:
    """The colour you clicked in the finished picture (r, g, b 0–1), as grade `which` of these meets it before its look:
    the table is read backwards. None for a grey."""
    np = _np()
    steps = [look(g) for g in grades]
    end = np.stack(_through(steps), 1)
    d = ((end - np.asarray(shown, np.float32)) ** 2).sum(1)
    near = np.argpartition(d, 24)[:24]
    rgb = np.stack([c[near] for c in _through(steps, until=which)], 1).mean(0)
    h, s = _hue(*(np.array([c]) for c in rgb))
    if s[0] < 0.045:
        return None
    wide = 0.25 + 0.25 * min(1.0, max(0.0, (0.25 - float(s[0])) / 0.2))       # (a pale colour's hue wavers: a wider reach)
    return {**ONE, "at": round(float(h[0]), 1), "sat": round(float(s[0]), 3), "wide": round(wide, 2), "rgb": [round(float(c), 3) for c in shown]}


# ------------------------------------------------------------------ automatic (30 Dec 2026)
def auto_grade(px) -> dict:
    """The sliders that put a clip right: what the natural correction makes of its pixels (N×3, 0–1: white balance off
    white and grey things, light, a little colour for dull pictures – vnatural), written as ordinary slider values, so
    you see what was done and can change it. {} when the clip is right as it is."""
    from . import vnatural
    np = _np()
    px = np.asarray(px, np.float64).reshape(-1, 3)
    if len(px) < 200:
        return {}
    px = px[:: max(1, len(px) // 200_000)]
    plan = vnatural.measure([px])
    some = px[:: max(1, len(px) // 4000)]
    want = some + 0.85 * (np.clip(vnatural.correct(some, plan), 0, 1) - some)      # (a good clip is left near what it is)
    keys = ("exposure", "contrast", "highlights", "shadows", "temperature", "tint", "vibrance")
    size = np.array([0.5, 0.3, 0.6, 0.6, 0.4, 0.4, 0.8])                     # (a usual step of each)
    low = np.array([-1.5, -0.4, -1, -1, -0.6, -0.6, 0.0])
    top = np.array([1.5, 0.6, 1, 1, 0.6, 0.6, 0.6])
    if plan["wb_confidence"] <= 0:                                           # (nothing white in it: its colours are its own)
        low[4:6] = top[4:6] = 0.0
    q = [np.clip(np.round(some[:, c] * 255), 0, 255).astype(int) for c in range(3)]
    at = np.arange(256)

    def result(v):
        g = look(dict(zip(keys, v)))
        tabs = [np.interp(q[c], at, _smooth(channel_tables(g)[c])) for c in range(3)]
        return np.stack(_colour_part(g, *tabs), 1).ravel()
    v = np.zeros(len(keys))
    for _round in range(6):                                                   # (least squares, held near zero)
        now = result(v)
        J = np.stack([(result(v + size * 0.2 * (np.arange(len(v)) == i)) - now) / 0.2 for i in range(len(v))], 1)
        A = J.T @ J / len(now) + np.eye(len(v)) * 2e-5
        step = np.linalg.solve(A, J.T @ (want.ravel() - now) / len(now) - 2e-5 * v / size)
        v = np.clip(v + step * size, low, top)
    if np.abs(result(v) - some.ravel()).mean() < 0.006:                       # (nothing you would see)
        return {}
    return {k: round(float(x), 2) for k, x in zip(keys, v) if abs(x) >= 0.02}


def _smooth(tab):
    """A 256-step table without its rounding (for measuring how it bends)."""
    np = _np()
    t = tab.astype(np.float64) / 255.0
    return np.convolve(np.pad(t, 2, mode="edge"), np.ones(5) / 5, "valid")


def lut_ok(path: str) -> str:
    """'' when the file is a usable .cube LUT, otherwise why not."""
    try:
        read_cube(path)
        return ""
    except (ValueError, OSError) as e:
        return str(e)


# ------------------------------------------------------------------ match to a clip (Phase 90)
def apply_np(px, grade: dict, keep: bool = True):
    """The grade on N×3 pixels (0–1 floats) – the same colour table the compositor uses."""
    np = _np()
    t = table(grade, keep)
    if t is None:
        return px
    q = np.clip(np.round(px * 255), 0, 255).astype(np.uint32)
    idx = ((q[:, 0] >> 1) << 14) | ((q[:, 1] >> 1) << 7) | (q[:, 2] >> 1)
    v = t[idx]
    return np.stack([(v >> 16) & 255, (v >> 8) & 255, v & 255], 1).astype(np.float32) / 255.0


def match_grade(src_px, ref_px) -> dict:
    """A grade that gives the source pixels (N×3, 0–1, as they are) the colours of the reference pixels (as they
    look with their own grade): each colour's middle and spread brought to the reference's (robust: the 2 % at each
    end left aside) – a straight line per colour, written as the lift and gain the wheels show (lift = where black
    lands, gain = the slope), then checked once on the pixels and corrected."""
    np = _np()
    src = np.asarray(src_px, np.float32).reshape(-1, 3)
    ref = np.asarray(ref_px, np.float32).reshape(-1, 3)
    if len(src) < 16 or len(ref) < 16:
        return {}

    def stats(px):
        lo, mid, hi = np.percentile(px, [2, 50, 98], axis=0)
        return lo, mid, hi
    lift, gain = [0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]
    grade: dict = {}
    for _round in range(2):
        cur = apply_np(src, grade) if grade else src
        s_lo, s_mid, s_hi = stats(cur)
        r_lo, r_mid, r_hi = stats(ref)
        for ch in range(3):
            spread_s = max(1e-3, float(s_hi[ch] - s_lo[ch]))
            a = max(0.5, min(2.0, float(r_hi[ch] - r_lo[ch]) / spread_s))    # the slope
            b = float(r_mid[ch]) - a * float(s_mid[ch])                        # (middle lands on the middle)
            # this round's line on top of what is there: v' = a·v + b with v = gn·(1−lf)·x + gn·lf
            gn0 = 1.0 + gain[0] + gain[ch + 1]
            lf0 = lift[0] + lift[ch + 1]
            A, B = a * gn0 * (1 - lf0), a * gn0 * lf0 + b
            gn = max(0.5, min(1.6, A + B))
            lf = max(-0.25, min(0.25, B / gn if gn else 0.0))
            gain[ch + 1] = round(gn - 1.0, 4)
            lift[ch + 1] = round(lf, 4)
        grade = {"lift": list(lift), "gain": list(gain)}
    return grade


# ------------------------------------------------------------------ applying
def apply(img, grade: dict):
    """A graded copy of a QImage (RGB32 or ARGB32; transparency kept) – one table lookup per pixel."""
    from PySide6.QtGui import QImage
    np = _np()
    t = table(grade)
    if t is None:
        return img
    fmt = img.format()
    work = img.convertToFormat(QImage.Format_ARGB32) if fmt not in (QImage.Format_RGB32, QImage.Format_ARGB32) \
        else img.copy()
    w, h = work.width(), work.height()
    v = np.frombuffer(work.bits(), np.uint32).reshape(h, work.bytesPerLine() // 4)[:, :w]
    idx = (((v >> 17) & 0x7F) << 14) | (((v >> 9) & 0x7F) << 7) | ((v >> 1) & 0x7F)
    v[...] = (v & 0xFF000000) | t[idx]
    return work if work.format() == fmt else work.convertToFormat(fmt)


# ------------------------------------------------------------------ scopes
def _glow(acc):
    """Counts to brightness: anything there shows, crowded places brighter (log, against the busiest 1 %)."""
    np = _np()
    if not (acc > 0).any():
        return acc
    top = float(np.percentile(acc[acc > 0], 99))
    out = np.clip(np.log1p(acc) / max(1e-6, np.log1p(top)), 0, 1)
    return np.where(acc > 0, 0.3 + 0.7 * out, 0.0)


def scopes(img, kind: str, width: int = 256, height: int = 256):
    """A scope of a picture as a QImage: "waveform" (luma by column), "parade" (R, G, B side by side),
    "vectorscope" (colour as hue / strength) or "histogram" (R, G, B and luma)."""
    from PySide6.QtGui import QImage
    np = _np()
    small = img.scaledToWidth(min(img.width(), 360)).convertToFormat(QImage.Format_RGB32)
    w, h = small.width(), small.height()
    a = np.frombuffer(small.constBits(), np.uint8).reshape(h, small.bytesPerLine())[:, :w * 4].reshape(h, w, 4)
    b, g, r = a[..., 0].astype(np.float32), a[..., 1].astype(np.float32), a[..., 2].astype(np.float32)
    canvas = np.zeros((height, width, 3), np.float32)

    def column_hist(vals, x0, x1, colour):
        cols = np.clip((np.arange(vals.shape[1]) * (x1 - x0) / vals.shape[1] + x0).astype(int), x0, x1 - 1)
        rows = np.clip((255 - vals) * (height - 1) / 255, 0, height - 1).astype(int)
        acc = np.zeros((height, width), np.float32)
        np.add.at(acc, (rows.ravel(), np.broadcast_to(cols, vals.shape).ravel()), 1.0)
        acc = _glow(acc)
        for i, c in enumerate(colour):
            canvas[..., i] += acc * c
    if kind == "waveform":
        column_hist(_luma(r, g, b), 0, width, (0.55, 1.0, 0.55))
    elif kind == "parade":
        third = width // 3
        for i, (vals, col) in enumerate(((r, (1.0, 0.3, 0.3)), (g, (0.3, 1.0, 0.3)), (b, (0.35, 0.5, 1.0)))):
            column_hist(vals, i * third, (i + 1) * third, col)
    elif kind == "vectorscope":
        y = _luma(r, g, b)
        cb = (b - y) / 1.8556
        cr = (r - y) / 1.5748
        size = min(width, height)
        xs = np.clip(width / 2 + cb / 128 * size / 2 * 0.95, 0, width - 1).astype(int)
        ys = np.clip(height / 2 - cr / 128 * size / 2 * 0.95, 0, height - 1).astype(int)
        acc = np.zeros((height, width), np.float32)
        np.add.at(acc, (ys.ravel(), xs.ravel()), 1.0)
        acc = _glow(acc)
        canvas[..., 0] += acc * 0.6
        canvas[..., 1] += acc * 1.0
        canvas[..., 2] += acc * 0.6
        yy, xx = np.mgrid[0:height, 0:width]
        ring = np.abs(np.hypot(xx - width / 2, yy - height / 2) - size / 2 * 0.95) < 0.8
        canvas[ring] += 0.25
        ang = math.radians(123.0)                       # (Phase 90: the skin-tone line – every skin lies near it)
        for k in range(int(size / 2 * 0.95)):
            x = int(round(width / 2 + math.cos(ang) * k))
            y = int(round(height / 2 - math.sin(ang) * k))
            if 0 <= x < width and 0 <= y < height:
                canvas[y, x] += np.array([0.35, 0.3, 0.25], np.float32)
    else:                                               # histogram
        for vals, col in ((r, (1.0, 0.25, 0.25)), (g, (0.25, 1.0, 0.25)), (b, (0.3, 0.45, 1.0)),
                          (_luma(r, g, b), (0.8, 0.8, 0.8))):
            hist = np.bincount(np.clip(vals, 0, 255).astype(int).ravel(), minlength=256)[:256].astype(np.float32)
            hist = np.sqrt(hist / max(1.0, float(np.percentile(hist, 99.5))))
            hist = np.clip(hist, 0, 1)
            xs = (np.arange(256) * width / 256).astype(int)
            for x, v in zip(xs, hist):
                top = int(height - v * (height - 2))
                canvas[top:, x] += np.array(col, np.float32) * 0.35
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):            # (guide lines: 0, 25, 50, 75, 100 %)
        if kind in ("waveform", "parade"):
            yline = int((1 - frac) * (height - 1))
            canvas[yline, :, :] += 0.18
    out = np.clip(canvas * 255, 0, 255).astype(np.uint8)
    rgba = np.empty((height, width, 4), np.uint8)
    rgba[..., 0], rgba[..., 1], rgba[..., 2], rgba[..., 3] = out[..., 2], out[..., 1], out[..., 0], 255
    q = QImage(rgba.tobytes(), width, height, width * 4, QImage.Format_RGB32)
    return q.copy()


def angle_strength(rgb_push) -> tuple[float, float]:
    """(hue angle in degrees, strength) of a wheel's colour push [r, g, b] – for drawing the wheel's dot."""
    r, g, b = (float(v) for v in rgb_push)
    x = (2 * r - g - b) / 2
    y = math.sqrt(3) / 2 * (g - b)
    return math.degrees(math.atan2(y, x)), math.hypot(x, y)


def push_from(angle_deg: float, strength: float) -> list[float]:
    """A wheel position (angle, strength) as a colour push [r, g, b] that keeps the brightness (sums to 0)."""
    a = math.radians(angle_deg)
    x, y = math.cos(a) * strength, math.sin(a) * strength
    r = 2 / 3 * x
    g = -1 / 3 * x + 1 / math.sqrt(3) * y
    b = -1 / 3 * x - 1 / math.sqrt(3) * y
    return [round(r, 4), round(g, 4), round(b, 4)]
