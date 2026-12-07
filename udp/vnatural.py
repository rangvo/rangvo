"""Phase 108 (second round, 5 Dec 2026) – natural colour correction, then an optional look. numpy only, no files.

The owner, on his red-shirt phone clip: "color correction does not mean boosting all the colours randomly or
changing the hue … restore the actual color of the footage". So, as a colourist works:

1. **Correct** (`measure` once per clip from its own frames, then `correct` – the same numbers for every frame, so
   nothing flickers):
   * **White balance** from the surfaces most likely white or grey (bright enough, not clipped, the least coloured
     after a grey-world guess, never skin) – walls and paper come out white. A share of the light's own colour is
     kept (`KEEP_WARMTH`), so a room lit by a warm bulb still feels warm, not blue. When the picture has no such
     surfaces (a sunset, a red wall) the correction is made smaller (`confidence`).
   * **Light** on brightness only (luminance), so no colour changes its hue: the black and white points from the
     clip (a washed-out black made black, never crushed), the middle brightness put right only when it is clearly
     off, contrast eased towards a well-exposed spread (more for a flat picture, none for one already punchy),
     and highlights rolled off softly into white – a bright colour fades to white, never to pink or cyan.
   * **Vibrance**: a little more colour for dull colours only; skin and already-strong colours left alone.
2. **Look** (`look`, optional, on top of the corrected picture; skin kept skin): *warm* – warm light, deeper
   shadows; *teal_orange* – cool shadows, warm light and skin; *film* – film's soft black and gentle top, slightly
   warm, less saturated (the grain and highlight glow are done by FFmpeg in venhance); *moody* – quieter colour,
   lifted blacks, cooler.

Every step works pixel by pixel, so the whole thing is baked into the clip's 3D LUT (venhance.build_cube)."""
from __future__ import annotations

import math

import numpy as np

LUMA = np.array([0.2126, 0.7152, 0.0722])
KEEP_WARMTH = 0.35            # share of the light's own colour kept by the white balance
MAX_GAIN = 1.5                # (the white balance never multiplies a channel by more than this, or less than 1/it)
LOOKS = {"natural": "Natural", "warm": "Cinematic warm", "teal_orange": "Teal & orange", "film": "Film",
         "moody": "Soft / moody"}


def to_lin(x):
    x = np.asarray(x, dtype=np.float64)
    return np.where(x <= 0.04045, x / 12.92, ((np.maximum(x, 0) + 0.055) / 1.055) ** 2.4)


def to_disp(x):
    x = np.maximum(np.asarray(x, dtype=np.float64), 0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - 0.055)


def hue_sat(rgb):
    """Hue (degrees) and saturation (0–1) of display RGB, N×3."""
    rgb = np.asarray(rgb, dtype=np.float64)
    mx, mn = rgb.max(-1), rgb.min(-1)
    d = mx - mn
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    with np.errstate(invalid="ignore", divide="ignore"):
        h = np.where(mx == r, ((g - b) / np.where(d == 0, 1, d)) % 6,
                     np.where(mx == g, (b - r) / np.where(d == 0, 1, d) + 2, (r - g) / np.where(d == 0, 1, d) + 4))
    return (h * 60) % 360, np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0)


def skin_weight(rgb):
    """0–1: how much a display colour looks like skin (any skin tone: hue 5–45°, moderate saturation)."""
    h, s = hue_sat(rgb)
    hw = np.exp(-(((h - 22 + 180) % 360 - 180) / 16) ** 2)
    sw = np.clip((s - 0.12) / 0.1, 0, 1) * np.clip((0.75 - s) / 0.15, 0, 1)
    return hw * sw


# ============================================================================================== measuring a clip
def measure(frames) -> dict:
    """The correction for a clip, from its frames (display RGB 0–1 floats, H×W×3 each – the picture as it will be
    seen, after any Log / HDR conversion)."""
    px = np.concatenate([np.asarray(f, dtype=np.float64).reshape(-1, 3) for f in frames])
    if len(px) > 400_000:
        px = px[:: len(px) // 400_000 + 1]
    lin = to_lin(np.clip(px, 0, 1))
    y = lin @ LUMA
    # ---- white balance
    gw = lin.mean(0)
    gw = gw / max(gw.mean(), 1e-6)
    q = lin / np.maximum(gw, 1e-6)
    chroma = (q.max(1) - q.min(1)) / np.maximum(q.max(1), 1e-6)
    ok = (y > np.percentile(y, 40)) & (lin.max(1) < 0.92) & (skin_weight(px) < 0.3)
    gains, conf = np.ones(3), 0.0
    if ok.sum() > 200:
        sel = ok & (chroma <= np.percentile(chroma[ok], 20))
        ref = lin[sel].mean(0)
        cast = (ref.max() - ref.min()) / max(ref.max(), 1e-6)
        # Is that the colour of the light on white, or simply a coloured surface? Light from bulbs, tubes, the sun and
        # the sky lies along warm ↔ cool, with little green / magenta (`tint`); a green or red wall doesn't. A warm
        # bulb on a white wall easily makes a 40 % cast – that is exactly what to correct.
        tint = math.log(max(ref[1], 1e-6) ** 2 / max(ref[0] * ref[2], 1e-12))
        warm = math.log(max(ref[0], 1e-6) / max(ref[2], 1e-6))
        # (where a glowing light – the blackbody line, 2500–10000 K, worked out from the CIE colours in linear sRGB
        #  – puts green against red and blue for that warmth; a tube's slight green is still a light)
        expect = 0.07 * warm + 0.07 * warm * warm if warm >= 0 else 0.45 * warm
        conf = float(np.clip((0.7 - cast) / 0.2, 0, 1) * np.clip((0.3 - abs(tint - expect)) / 0.15, 0, 1)) \
            if cast > 0.03 else 0.0
        keep = KEEP_WARMTH if warm >= 0 else 0.6       # (a cool cast – shade, an overcast sky – is kept more)
        if conf > 0:
            g = (ref.mean() / np.maximum(ref, 1e-6)) ** ((1 - keep) * conf)
            g = np.clip(g / (g @ LUMA), 1 / MAX_GAIN, MAX_GAIN)
            gains = g / (g @ LUMA)
    # ---- light (after the white balance)
    yb = (lin * gains) @ LUMA
    black = float(np.percentile(yb, 0.5))
    white = float(np.percentile(yb, 99.7))
    black_fix = black if black > 0.004 else 0.0            # (a washed-out black is made black, a real one kept)
    span = max(white - black_fix, 0.05)
    scale = min(1 / span, 2.0) if white < 0.85 else 1 / max(span, 0.85)   # (a dim top is lifted, at most a stop)
    yn = np.clip((yb - black_fix) * scale, 1e-5, None)
    key = float(np.exp(np.log(yn).mean()))
    off = math.log2(0.16 / max(key, 1e-5))
    exposure = 0.0 if abs(off) <= 0.6 else max(-1.5, min(1.5, (off - math.copysign(0.6, off)) * 0.5))
    lg = np.log2(yn * 2 ** exposure)
    spread = float(np.percentile(lg, 90) - np.percentile(lg, 10))
    contrast = float(np.clip(4.0 / max(spread, 1.0), 0.95, 1.25)) if spread < 4.0 else 1.0
    # ---- vibrance (dull pictures only)
    h, s = hue_sat(px)
    mid = (y > 0.05) & (y < 0.8) & (skin_weight(px) < 0.3)
    sat = float(s[mid].mean()) if mid.any() else float(s.mean())
    vib = float(np.clip((0.32 - sat) / 0.32, 0, 0.35))
    return {"gains": [round(float(x), 4) for x in gains], "wb_confidence": round(conf, 3),
            "black": round(black_fix, 5), "scale": round(float(scale), 4), "exposure": round(float(exposure), 3),
            "contrast": round(contrast, 3), "vibrance": round(vib, 3)}


NEUTRAL = {"gains": [1.0, 1.0, 1.0], "wb_confidence": 0.0, "black": 0.0, "scale": 1.0, "exposure": 0.0,
           "contrast": 1.0, "vibrance": 0.0}


# ============================================================================================== applying it
def _curve(y, contrast):
    """Brightness → brightness: a log-space S around grey 0.18 (no change at contrast 1), then a shoulder that leaves
    everything under 80 % alone and brings anything brighter smoothly up to 1, never past it."""
    y2 = 0.18 * (np.maximum(y, 1e-6) / 0.18) ** contrast
    k = 0.8
    return np.where(y2 <= k, y2, k + (1 - k) * np.tanh((y2 - k) / (1 - k)))


def roll_to_white(lin, y_target, y_from=None):
    """RGB brought to a new brightness keeping its hue. Where the curve squeezed the highlights (y_from: the
    brightness before it, when known) the colour fades towards white as film does – in proportion to the squeeze;
    and a channel that would pass 1 is brought in by fading, never by clipping (no hue flips)."""
    y = np.maximum(lin @ LUMA, 1e-6)[..., None]
    t = y_target[..., None]
    out = lin * (t / y)
    if y_from is not None:
        f = np.asarray(y_from, dtype=np.float64)[..., None]
        squeeze = np.clip((f - t) / np.maximum(f, 1e-6) * 3, 0, 1)
        w = np.clip((t - 0.5) / 0.5, 0, 1) * squeeze
        out = out * (1 - w) + t * w
    m = out.max(-1, keepdims=True)
    k = np.where(m > 1, (1 - t) / np.maximum(m - t, 1e-6), 1.0)
    return np.clip(t + (out - t) * np.clip(k, 0, 1), 0, 1)


def correct(rgb, p: dict):
    """Display RGB (N×3, 0–1) → corrected display RGB."""
    rgb = np.clip(np.asarray(rgb, dtype=np.float64), 0, 1)
    lin = to_lin(rgb) * np.asarray(p["gains"])
    y = lin @ LUMA
    yn = np.clip((y - p["black"]) * p["scale"], 0, None) * 2 ** p["exposure"]
    yt = np.clip(_curve(yn, p["contrast"]), 0, 1)
    out = to_disp(roll_to_white(np.maximum(lin, 0), yt, yn))
    if p["vibrance"] > 0:
        _h, s = hue_sat(out)
        k = p["vibrance"] * (1 - s) * (1 - 0.8 * skin_weight(out))
        yd = (out @ LUMA)[..., None]
        out = yd + (out - yd) * (1 + k[..., None])
    return np.clip(out, 0, 1)


def look(rgb, name: str, strength: float = 1.0):
    """A look on top of the corrected picture (display RGB N×3). Natural (or unknown) leaves it as it is."""
    rgb = np.clip(np.asarray(rgb, dtype=np.float64), 0, 1)
    if name not in LOOKS or name == "natural" or strength <= 0:
        return rgb
    lin = to_lin(rgb)
    y = lin @ LUMA
    yd = to_disp(y)                                    # (brightness as seen, 0–1)
    skin = skin_weight(rgb)[..., None]
    lo = np.clip(1 - yd / 0.45, 0, 1)[..., None]       # (shadows)
    hi = np.clip((yd - 0.5) / 0.5, 0, 1)[..., None]    # (light)
    out = rgb.copy()
    if name == "warm":
        y2 = _curve(y, 1.12)
        out = to_disp(roll_to_white(lin, np.clip(y2, 0, 1), y))
        out = out + hi * np.array([0.05, 0.018, -0.045]) + lo * np.array([0.0, -0.006, 0.01])
    elif name == "teal_orange":
        y2 = _curve(y, 1.1)
        out = to_disp(roll_to_white(lin, np.clip(y2, 0, 1), y))
        tint = lo * np.array([-0.06, 0.015, 0.05]) + hi * np.array([0.05, 0.012, -0.045])
        out = out + tint * (1 - skin) + skin * np.array([0.02, 0.006, -0.02])
    elif name == "film":
        y2 = _curve(y, 1.08)
        out = to_disp(roll_to_white(lin, np.clip(y2, 0, 1), y))
        out = 0.035 + out * (0.955 - 0.035) / 1.0                 # (black a little lifted, white a little held)
        g = (out @ LUMA)[..., None]
        out = g + (out - g) * 0.9 + hi * np.array([0.02, 0.008, -0.015])
    elif name == "moody":
        g = (rgb @ LUMA)[..., None]
        out = g + (rgb - g) * (0.78 + 0.15 * skin)
        out = 0.05 + out * 0.9 + lo * np.array([-0.01, 0.0, 0.015])
    out = np.clip(out, 0, 1)
    return rgb + (out - rgb) * float(strength)
