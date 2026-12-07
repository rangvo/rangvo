"""Phase 108 – the colour maths behind automatic enhancement (udp/venhance.py). No files, no FFmpeg, no widgets:
numpy only, so every curve can be checked on its own.

* **Log curves** – how each camera writes light as a "flat" picture, and back again (`decode` → scene light where
  an 18 % grey card is 0.18; `encode` the other way, used by the tests to make Log test clips). The formulas are the
  makers' published ones: Sony S-Log3, Panasonic V-Log, Canon C-Log3, Fujifilm F-Log and F-Log2, Nikon N-Log, Apple
  Log; and the two HDR curves phones record – HLG (iPhone, many Androids) and PQ (HDR10). `generic` is for a flat
  picture whose curve isn't known (DJI D-Log M, Samsung Log, GoPro flat …): a plain log curve fitted to the clip's
  own grey and black (`generic_from`).
* **Colour spaces** – each Log curve comes with the camera's wide colour space (S-Gamut3.Cine, V-Gamut, Cinema
  Gamut, Rec.2020); `gamut_matrix` brings it to Rec.709 (the colours of every ordinary screen), worked out from the
  published primaries, so no table is copied.
* **To the screen** (`to_display`) – scene light → Rec.709: clipped sensor highlights made white, the colour space
  changed, colours a screen can't show pulled in towards grey (never clipped into another hue), then a film-like
  tone curve on the brightness (`tone`, the widely used ACES fit by K. Narkowicz: grey 18 % ends near 44 %, a white
  card near 83 %, ~6 stops above grey roll off softly instead of burning) with each colour scaled along and fading
  to white where squeezed (vnatural.roll_to_white – hue kept), and the screen's gamma (2.4).
* `cube_text` writes any of these as a .cube 3D LUT (the format FFmpeg's lut3d, the Editor's Colour panel
  (vgrade) and every grading app read)."""
from __future__ import annotations

import math

import numpy as np

# ---------------------------------------------------------------------------------------------- colour spaces
WHITE_D65 = (0.3127, 0.3290)
PRIMARIES = {                                    # (red, green, blue) as CIE xy – the makers' published values
    "rec709": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
    "rec2020": ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
    "sgamut3cine": ((0.766, 0.275), (0.225, 0.800), (0.089, -0.087)),
    "vgamut": ((0.730, 0.280), (0.165, 0.840), (0.100, -0.030)),
    "cinemagamut": ((0.740, 0.270), (0.170, 1.140), (0.080, -0.100)),
}


def _to_xyz(name: str) -> np.ndarray:
    """RGB → XYZ for a colour space with a D65 white (every one here has it)."""
    def xyz(xy):
        x, y = xy
        return np.array([x / y, 1.0, (1 - x - y) / y])
    m = np.stack([xyz(p) for p in PRIMARIES[name]], 1)
    s = np.linalg.solve(m, xyz(WHITE_D65))
    return m * s


def gamut_matrix(src: str, dst: str = "rec709") -> np.ndarray:
    """3×3: linear RGB in `src` → linear RGB in `dst` (rows: out channel)."""
    if src == dst:
        return np.eye(3)
    return np.linalg.inv(_to_xyz(dst)) @ _to_xyz(src)


# ---------------------------------------------------------------------------------------------- the curves
# Each: (name shown, colour space, black code, decode(code) -> linear, encode(linear) -> code). Codes are 0–1
# full range (a 10-bit 0–1023 value / 1023). Linear: 0.18 = an 18 % grey card.

def _slog3_dec(v):
    v = np.asarray(v, dtype=np.float64)
    return np.where(v >= 171.2102946929 / 1023, 10 ** ((v * 1023 - 420) / 261.5) * 0.19 - 0.01,
                    (v * 1023 - 95) * 0.01125 / (171.2102946929 - 95))


def _slog3_enc(x):
    x = np.asarray(x, dtype=np.float64)
    return np.where(x >= 0.01125, (420 + 261.5 * np.log10((np.maximum(x, 0.01125) + 0.01) / 0.19)) / 1023,
                    (x * (171.2102946929 - 95) / 0.01125 + 95) / 1023)


_VL = (0.00873, 0.241514, 0.598206)


def _vlog_dec(v):
    b, c, d = _VL
    v = np.asarray(v, dtype=np.float64)
    return np.where(v < 0.181, (v - 0.125) / 5.6, 10 ** ((v - d) / c) - b)


def _vlog_enc(x):
    b, c, d = _VL
    x = np.asarray(x, dtype=np.float64)
    return np.where(x < 0.01, 5.6 * x + 0.125, c * np.log10(np.maximum(x, 0.01) + b) + d)


def _clog3_dec(v):
    v = np.asarray(v, dtype=np.float64)
    x = np.where(v < 0.097465473, -(10 ** ((0.12783901 - v) / 0.36726845) - 1) / 14.98325,
                 np.where(v <= 0.15277891, (v - 0.12512219) / 1.9754798,
                          (10 ** ((v - 0.12240537) / 0.36726845) - 1) / 14.98325))
    return x * 0.9


def _clog3_enc(lin):
    x = np.asarray(lin, dtype=np.float64) / 0.9
    return np.where(x < -0.014, -0.36726845 * np.log10(np.maximum(-x * 14.98325 + 1, 1e-9)) + 0.12783901,
                    np.where(x <= 0.014, 1.9754798 * x + 0.12512219,
                             0.36726845 * np.log10(np.maximum(x * 14.98325 + 1, 1e-9)) + 0.12240537))


def _fuji(a, b, c, d, e, f, cut1):
    cut2 = e * cut1 + f

    def dec(v):
        v = np.asarray(v, dtype=np.float64)
        return np.where(v >= cut2, (10 ** ((v - d) / c) - b) / a, (v - f) / e)

    def enc(x):
        x = np.asarray(x, dtype=np.float64)
        return np.where(x >= cut1, c * np.log10(a * np.maximum(x, cut1) + b) + d, e * x + f)
    return dec, enc


_flog_dec, _flog_enc = _fuji(0.555556, 0.009468, 0.344676, 0.790453, 8.735631, 0.092864, 0.00089)
_flog2_dec, _flog2_enc = _fuji(5.555556, 0.064829, 0.245281, 0.384316, 8.799461, 0.092864, 0.000889)


def _nlog_dec(v):
    v = np.asarray(v, dtype=np.float64)
    return np.where(v < 452 / 1023, (np.maximum(v, 0) * 1023 / 650) ** 3 - 0.0075, np.exp((v * 1023 - 619) / 150))


def _nlog_enc(x):
    x = np.asarray(x, dtype=np.float64)
    return np.where(x < 0.328, 650 * np.cbrt(np.maximum(x + 0.0075, 0)) / 1023,
                    (150 * np.log(np.maximum(x, 0.328)) + 619) / 1023)


_AL = (-0.05641088, 0.01, 47.28711236, 0.00964052, 0.08550479, 0.69336945)   # R0, Rt, c, β, γ, δ (Apple Log)


def _alog_dec(v):
    r0, rt, c, b, g, d = _AL
    pt = c * (rt - r0) ** 2
    v = np.asarray(v, dtype=np.float64)
    return np.where(v >= pt, 2 ** ((v - d) / g) - b, np.where(v >= 0, np.sqrt(np.maximum(v, 0) / c) + r0, r0))


def _alog_enc(x):
    r0, rt, c, b, g, d = _AL
    x = np.asarray(x, dtype=np.float64)
    return np.where(x >= rt, g * np.log2(np.maximum(x, rt) + b) + d, np.where(x >= r0, c * (x - r0) ** 2, 0.0))


_HLG = (0.17883277, 0.28466892, 0.55991073)
HLG_GREY = 0.38                                  # an 18 % grey card in HLG (ITU-R BT.2408)


def _hlg_raw(v):
    a, b, c = _HLG
    v = np.clip(np.asarray(v, dtype=np.float64), 0, 1)
    return np.where(v <= 0.5, v * v / 3, (np.exp((v - c) / a) + b) / 12)


_HLG_K = 0.18 / float(_hlg_raw(HLG_GREY))


def _hlg_dec(v):
    return _hlg_raw(v) * _HLG_K


def _hlg_enc(x):
    a, b, c = _HLG
    e = np.clip(np.asarray(x, dtype=np.float64) / _HLG_K, 0, 1)
    return np.where(e <= 1 / 12, np.sqrt(3 * e), a * np.log(np.maximum(12 * e - b, 1e-12)) + c)


_PQ = (0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875)
PQ_GREY_NITS = 26.0                              # an 18 % grey card in PQ (ITU-R BT.2408: 203-nit white)


def _pq_dec(v):
    m1, m2, c1, c2, c3 = _PQ
    p = np.clip(np.asarray(v, dtype=np.float64), 0, 1) ** (1 / m2)
    nits = 10000 * (np.maximum(p - c1, 0) / (c2 - c3 * p)) ** (1 / m1)
    return nits * 0.18 / PQ_GREY_NITS


def _pq_enc(x):
    m1, m2, c1, c2, c3 = _PQ
    y = np.clip(np.asarray(x, dtype=np.float64) * PQ_GREY_NITS / 0.18 / 10000, 0, 1) ** m1
    return ((c1 + c2 * y) / (1 + c3 * y)) ** m2


# How the codes sit in the file: "cv" – the maker's formula gives the stored 10-bit code value / 1023 (Sony,
# Panasonic, Fujifilm, Nikon: S-Log3 black is code 95, grey 420); "ire" – the formula gives the video level, 0 at
# code 64 and 1 at 940 (Canon's own conversion, Apple Log, HLG and PQ). FFmpeg reads a video-range file as video
# levels.
CV_LEVELS = {"slog3", "vlog", "flog", "flog2", "nlog"}


def code_from_signal(key: str, x, full_range: bool = False):
    """What FFmpeg read (0–1: video levels, or full-range when the file says so) → the curve's own code."""
    x = np.asarray(x, dtype=np.float64)
    if key in CV_LEVELS:
        return x if full_range else (x * 876 + 64) / 1023
    if key in _CURVES and full_range:
        return (x * 1023 - 64) / 876
    return x


def signal_from_code(key: str, c, full_range: bool = False):
    """The other way (used to make test clips as a camera would)."""
    c = np.asarray(c, dtype=np.float64)
    if key in CV_LEVELS:
        return c if full_range else (c * 1023 - 64) / 876
    if key in _CURVES and full_range:
        return (c * 876 + 64) / 1023
    return c


PROFILES = {
    # key: (shown, colour space, black code)
    "slog3": ("Sony S-Log3", "sgamut3cine", 95 / 1023),
    "vlog": ("Panasonic V-Log", "vgamut", 0.125),
    "clog3": ("Canon C-Log3", "cinemagamut", 0.12512219),
    "flog": ("Fujifilm F-Log", "rec2020", 0.092864),
    "flog2": ("Fujifilm F-Log2", "rec2020", 0.092864),
    "nlog": ("Nikon N-Log", "rec2020", float(_nlog_enc(0.0))),
    "applelog": ("Apple Log", "rec2020", float(_alog_enc(0.0))),
    "hlg": ("HDR (HLG)", "rec2020", 0.0),
    "pq": ("HDR (PQ)", "rec2020", 0.0),
    "generic": ("Log (other camera)", "rec709", 0.0),
}
LOG_KEYS = ("slog3", "vlog", "clog3", "flog", "flog2", "nlog", "applelog")
_CURVES = {"slog3": (_slog3_dec, _slog3_enc), "vlog": (_vlog_dec, _vlog_enc), "clog3": (_clog3_dec, _clog3_enc),
           "flog": (_flog_dec, _flog_enc), "flog2": (_flog2_dec, _flog2_enc), "nlog": (_nlog_dec, _nlog_enc),
           "applelog": (_alog_dec, _alog_enc), "hlg": (_hlg_dec, _hlg_enc), "pq": (_pq_dec, _pq_enc)}
MAKERS = {"sony": "slog3", "panasonic": "vlog", "canon": "clog3", "fujifilm": "flog2", "nikon": "nlog",
          "apple": "applelog"}                    # (the Log a maker's cameras record today; the owner can change it)


def name(key: str) -> str:
    return PROFILES.get(key, ("Standard (Rec.709)",))[0]


def grey_code(key: str) -> float:
    """Where an 18 % grey card sits in this curve (0–1)."""
    if key in _CURVES:
        return float(_CURVES[key][1](0.18))
    return 0.41


def generic_from(grey: float, black: float) -> dict:
    """A plain log curve for a flat picture of an unknown camera: its middle grey and black as measured (kept in a
    sensible range); 0.085 of the range a stop – what the makers' Log curves use on average (0.073–0.11)."""
    return {"grey": float(min(0.55, max(0.33, grey))), "black": float(min(0.2, max(0.0, black))), "per_stop": 0.085}


def decode(key: str, v, generic: dict | None = None):
    """Code values (0–1) → scene light (0.18 = grey). Unknown keys and 'rec709' are not decoded here."""
    if key == "generic":
        g = generic or generic_from(0.42, 0.09)
        k, gr, bl = g["per_stop"], g["grey"], g["black"]
        floor = 2 ** ((bl - gr) / k)
        return 0.18 * (2 ** ((np.asarray(v, dtype=np.float64) - gr) / k) - floor) / (1 - floor)
    return _CURVES[key][0](v)


def encode(key: str, x, generic: dict | None = None):
    """Scene light → code values (0–1)."""
    if key == "generic":
        g = generic or generic_from(0.42, 0.09)
        k, gr, bl = g["per_stop"], g["grey"], g["black"]
        floor = 2 ** ((bl - gr) / k)
        x = np.maximum(np.asarray(x, dtype=np.float64), 0)
        return gr + k * np.log2(x / 0.18 * (1 - floor) + floor)
    return _CURVES[key][1](x)


# ---------------------------------------------------------------------------------------------- to the screen
def _luma(rgb):
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def into_gamut(rgb):
    """Linear Rec.709 with colours no screen can show (a channel below 0) pulled towards their own grey just far
    enough – the hue kept, nothing clipped into another colour."""
    rgb = np.asarray(rgb, dtype=np.float64)
    y = np.maximum(_luma(rgb), 0.0)[..., None]
    mn = rgb.min(-1, keepdims=True)
    s = np.where(mn < 0, y / np.maximum(y - mn, 1e-12), 1.0)
    return np.maximum(y + (rgb - y) * np.minimum(s, 1.0), 0.0)


PRE_EXPOSE = 0.6                                  # (the ACES fit is made for this; grey ends near 44 %)


def tone(x):
    """Scene light → screen light (0–1): the ACES film curve fit by K. Narkowicz (public domain formula)."""
    x = np.maximum(np.asarray(x, dtype=np.float64), 0) * PRE_EXPOSE
    return np.clip(x * (2.51 * x + 0.03) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0)


def to_display(rgb, key: str, exposure: float = 0.0, generic: dict | None = None, full_range: bool = False):
    """N×3 values as FFmpeg reads a `key` picture (0–1, video levels unless full_range) → N×3 Rec.709 code values
    (0–1) as a screen shows them. 'rec709' (or '') is returned as it is. exposure: stops added in scene light."""
    from .vnatural import roll_to_white                # (Phase 108, second round: hue kept, see below)
    rgb = np.asarray(rgb, dtype=np.float64)
    if key in ("", "rec709"):
        return np.clip(rgb, 0, 1)
    code = code_from_signal(key, rgb, full_range)
    lin = np.maximum(decode(key, code, generic), 0)
    # a channel at the top of the curve is the sensor running out: such a highlight goes to white at its brightest
    # channel, so a clipped sky or glasses' glint never turns pink or cyan
    top = float(code_from_signal(key, 1.0, full_range)) if key in _CURVES else 1.0
    w = np.clip((code.max(-1) - (top - 0.06)) / 0.05, 0, 1)[..., None]
    lin = lin * (1 - w) + lin.max(-1, keepdims=True) * w
    m = gamut_matrix(PROFILES[key][1])
    lin = into_gamut(lin @ m.T) * (2.0 ** exposure)
    # the film curve on brightness only, the colour scaled with it (the same curve on each channel pushed strong reds
    # towards magenta); squeezed highlights fade towards white as film does
    y = lin @ np.array([0.2126, 0.7152, 0.0722])
    return roll_to_white(lin, tone(y), y) ** (1 / 2.4)


# ---------------------------------------------------------------------------------------------- .cube files
def grid(size: int = 33):
    """Every point of a size³ LUT, red changing fastest (the .cube order), as (size³)×3 floats 0–1."""
    s = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(s, s, s, indexing="ij")
    return np.stack([r.ravel(), g.ravel(), b.ravel()], 1)


def cube_text(values, size: int = 33, title: str = "Rangvo") -> str:
    """values: (size³)×3 outputs in grid() order → the text of a .cube file."""
    v = np.clip(np.asarray(values, dtype=np.float64), 0, 1)
    if v.shape != (size ** 3, 3):
        raise ValueError("a LUT needs size³ × 3 values")
    head = f'TITLE "{title}"\nLUT_3D_SIZE {size}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n'
    return head + "\n".join(f"{a:.6f} {b:.6f} {c:.6f}" for a, b, c in v) + "\n"


def stops(a: float, b: float) -> float:
    """How many stops b is above a (both > 0)."""
    return math.log2(max(b, 1e-9) / max(a, 1e-9))
