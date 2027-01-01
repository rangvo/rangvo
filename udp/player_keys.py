"""Player keyboard shortcuts: one key map for the whole Player.

The same map is used by the app's window *and* registered inside the video window (mpv), so a key does the
same thing whether you last clicked a button, the video, or nothing – in normal, minimal and full-screen view.
Keys are stored in Qt's portable text form ("Ctrl+Up", "Alt+Left", "Space", "V").
"""
from __future__ import annotations

# (action id, label shown in Settings, default keys)
ACTIONS: list[tuple[str, str, list[str]]] = [
    ("play_pause", "Play / pause", ["Space"]),
    ("stop", "Stop", []),
    ("fullscreen", "Full screen on / off", ["F"]),
    ("leave_fullscreen", "Leave full screen / minimal view", ["Esc"]),
    ("minimal", "Minimal view on / off", ["Ctrl+H"]),
    ("vol_up", "Volume up", ["Ctrl+Up", "Up"]),
    ("vol_down", "Volume down", ["Ctrl+Down", "Down"]),
    ("mute", "Mute on / off", ["M"]),
    ("jump_short_back", "Short jump back", ["Alt+Left", "Left"]),
    ("jump_short_fwd", "Short jump forward", ["Alt+Right", "Right"]),
    ("jump_medium_back", "Medium jump back", ["Ctrl+Left"]),
    ("jump_medium_fwd", "Medium jump forward", ["Ctrl+Right"]),
    ("frame_next", "Next frame (pauses)", ["."]),
    ("frame_prev", "Previous frame (pauses)", [","]),
    ("next", "Next in playlist", ["N"]),
    ("prev", "Previous in playlist", ["P"]),
    ("chapter_next", "Next chapter", ["Ctrl+PgDown"]),                       # Phase 145b
    ("chapter_prev", "Previous chapter", ["Ctrl+PgUp"]),
    ("channel_next", "Next TV channel", ["PgDown"]),
    ("channel_prev", "Previous TV channel", ["PgUp"]),
    ("channel_last", "The TV channel before this one", ["Backspace"]),       # Phase 145b
    ("tv_guide", "TV guide", ["E"]),
    ("live", "Live TV: back to now", []),
    ("sub_cycle", "Next subtitle track (then off)", ["V"]),
    ("audio_cycle", "Next audio track", ["B"]),
    ("sub_delay_minus", "Subtitles earlier (−0.1 s)", ["G"]),
    ("sub_delay_plus", "Subtitles later (+0.1 s)", ["H"]),
    ("what_said", "What did they say? 10 s back, with subtitles for that part", ["W"]),   # Phase 145b
    ("find_said", "Find what was said", ["Ctrl+F"]),
    ("speed_down", "Slower", ["["]),
    ("speed_up", "Faster", ["]"]),
    ("speed_normal", "Normal speed", ["="]),
    ("snapshot", "Snapshot", ["S"]),
    ("record", "Record TV channel / stream on / off", ["Ctrl+R"]),
    ("panel", "Side panel on / off", ["Ctrl+P"]),
    ("open_files", "Open files", ["Ctrl+O"]),
    ("open_network", "Open network stream", ["Ctrl+L"]),
    ("ab_loop", "A-B loop: start, end, off", ["L"]),                         # Phase 64
    ("bookmark_add", "Add a bookmark here", ["Ctrl+B"]),
    ("bookmark_next", "Next bookmark", ["Ctrl+Shift+Right"]),
    ("bookmark_prev", "Previous bookmark", ["Ctrl+Shift+Left"]),
]
LABELS = {a: label for a, label, _k in ACTIONS}
DEFAULTS = {a: list(k) for a, _l, k in ACTIONS}
MAX_KEYS = 2
# holding these keys repeats them; everything else happens once per press (holding Space mustn't flicker)
REPEATABLE = {"vol_up", "vol_down", "jump_short_back", "jump_short_fwd", "jump_medium_back", "jump_medium_fwd",
              "frame_next", "frame_prev", "speed_down", "speed_up", "sub_delay_minus", "sub_delay_plus"}
# fixed extras in the video window: mouse, keyboard media keys, and mpv keys that would shut the engine down
MOUSE = {"WHEEL_UP": "vol_up", "WHEEL_DOWN": "vol_down", "MBTN_LEFT_DBL": "fullscreen",
         "PLAYPAUSE": "play_pause", "PLAY": "play_pause", "PAUSE": "play_pause", "STOP": "stop", "NEXT": "next",
         "PREV": "prev", "MUTE": "mute", "q": "", "Q": "", "Ctrl+w": "", "Ctrl+W": "", "POWER": "", "CLOSE_WIN": ""}
# the same media keys in the app window (Qt's names)
MEDIA_QT = {"Toggle Media Play/Pause": "play_pause", "Media Play": "play_pause", "Media Pause": "play_pause",
            "Media Stop": "stop", "Media Next": "next", "Media Previous": "prev"}


def key_text(ev) -> str:
    """A Qt key event as portable text ("Ctrl+Up", "V", "{"). Shift is dropped for symbols, because the
    symbol already says it ("{" rather than "Shift+["); the number pad counts as the normal keys."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence
    key = ev.key()
    if key in (0, Qt.Key_unknown, Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_AltGr):
        return ""
    # 106.1 (checked on the owner's PC): on Windows, PySide's "~Qt.ShiftModifier" is an empty flag, so "mods &=
    # ~Shift" also took Ctrl away – Ctrl+9 was recorded as "9". Plain numbers instead of flag arithmetic.
    def val(f) -> int:
        return int(getattr(f, "value", f))
    shift, ctrl, alt, keypad = (val(Qt.ShiftModifier), val(Qt.ControlModifier), val(Qt.AltModifier),
                                val(Qt.KeypadModifier))
    mods = val(ev.modifiers()) & ~keypad & 0xFE000000
    if 0x20 < key < 0x0100_0000 and not (Qt.Key_A <= key <= Qt.Key_Z):
        mods &= ~shift
        if (mods & ctrl) and (mods & alt):
            # AltGr on German/French/… keyboards arrives as Ctrl+Alt: "[" typed with AltGr+8 is just "["
            mods &= ~(ctrl | alt)
    try:
        return QKeySequence(mods | int(key)).toString(QKeySequence.PortableText)
    except Exception:  # noqa: BLE001
        return ""


def normalize(key: str) -> str:
    """One spelling per key ("ctrl+up" -> "Ctrl+Up", "Escape" -> "Esc")."""
    if not key:
        return ""
    try:
        from PySide6.QtGui import QKeySequence
        seq = QKeySequence(key.strip())
        text = seq.toString(QKeySequence.PortableText)
        if text and seq.count() == 1:
            return text
    except Exception:  # noqa: BLE001  (no Qt in some tools)
        pass
    return key.strip()


def keymap(overrides: dict | None) -> dict[str, list[str]]:
    """Action -> keys: the defaults with the user's changes on top. Unknown actions/keys are ignored."""
    out = {a: list(k) for a, k in DEFAULTS.items()}
    for a, keys in (overrides or {}).items():
        if a in out and isinstance(keys, list):
            out[a] = [n for n in (normalize(k) for k in keys if isinstance(k, str)) if n][:MAX_KEYS]
    return out


def overrides(mapping: dict[str, list[str]]) -> dict[str, list[str]]:
    """Only what differs from the defaults (so later default improvements still reach the user)."""
    return {a: list(k) for a, k in mapping.items() if a in DEFAULTS and list(k) != DEFAULTS[a]}


def by_key(mapping: dict[str, list[str]]) -> dict[str, str]:
    """Key -> action (the first action wins if a key was given twice)."""
    out: dict[str, str] = {}
    for a, _l, _d in ACTIONS:
        for k in mapping.get(a, []):
            out.setdefault(k, a)
    return out


def conflicts(mapping: dict[str, list[str]]) -> dict[str, list[str]]:
    """Keys used by more than one action."""
    seen: dict[str, list[str]] = {}
    for a, _l, _d in ACTIONS:
        for k in mapping.get(a, []):
            seen.setdefault(k, []).append(a)
    return {k: v for k, v in seen.items() if len(v) > 1}


# ---------------------------------------------------------------- mpv key names
_MPV_NAMES = {
    "space": "SPACE", "esc": "ESC", "escape": "ESC", "return": "ENTER", "enter": "KP_ENTER", "tab": "TAB",
    "backspace": "BS", "del": "DEL", "delete": "DEL", "ins": "INS", "insert": "INS", "home": "HOME",
    "end": "END", "pgup": "PGUP", "pgdown": "PGDWN", "pageup": "PGUP", "pagedown": "PGDWN", "up": "UP",
    "down": "DOWN", "left": "LEFT", "right": "RIGHT", "print": "PRINT", "pause": "PAUSE", "menu": "MENU",
    "#": "SHARP", "volume up": "VOLUME_UP", "volume down": "VOLUME_DOWN", "volume mute": "MUTE",
    "media play": "PLAY", "media pause": "PAUSE", "toggle media play/pause": "PLAYPAUSE", "media stop": "STOP",
    "media next": "NEXT", "media previous": "PREV",
}


def _split(key: str) -> tuple[list[str], str]:
    """'Ctrl+Shift++' -> (['Ctrl', 'Shift'], '+')."""
    parts = key.split("+")
    if key.endswith("+"):                       # the key itself is "+"
        mods, base = [p for p in parts[:-2] if p], "+"
    else:
        mods, base = parts[:-1], parts[-1]
    return [m.strip() for m in mods], base.strip()


def to_mpv(key: str) -> str | None:
    """Qt key text -> mpv key name ("Ctrl+Up" -> "Ctrl+UP", "Shift+V" -> "V", "V" -> "v").
    Modifiers come in the order mpv (and python-mpv) expect: Shift, Ctrl, Alt, Meta."""
    if not key:
        return None
    mods, base = _split(key)
    mods_l = {m.lower() for m in mods}
    if not base:
        return None
    low = base.lower()
    shift = "shift" in mods_l
    if len(base) == 1 and base.isalpha():
        name = base.upper() if shift else base.lower()
        shift = False                            # mpv writes Shift+v as "V"
    elif len(base) == 1:
        name = _MPV_NAMES.get(base, base)
        shift = False                            # a symbol already includes Shift ("{" not "Shift+[")
    elif low in _MPV_NAMES:
        name = _MPV_NAMES[low]
    elif low.startswith("f") and low[1:].isdigit():
        name = base.upper()
    else:
        return None                              # a key mpv doesn't know: the app window still handles it
    out = []
    if shift:
        out.append("Shift")
    if "ctrl" in mods_l:
        out.append("Ctrl")
    if "alt" in mods_l:
        out.append("Alt")
    if "meta" in mods_l:
        out.append("Meta")
    return "+".join(out + [name])


def mpv_bindings(mapping: dict[str, list[str]]) -> dict[str, str]:
    """mpv key -> action for the video window. Default keys the user took away are bound to '' (ignored), so
    mpv's own meaning of that key (e.g. ↑ = jump 1 minute) never comes back."""
    out: dict[str, str] = {}
    for k, a in by_key(mapping).items():
        m = to_mpv(k)
        if m:
            out.setdefault(m, a)
    for m, a in list(out.items()):               # Caps Lock on: mpv sees "V" instead of "v"
        last = m.rsplit("+", 1)[-1]
        if len(last) == 1 and last.islower() and a:
            out.setdefault(m[:-1] + last.upper(), a)
    for keys in DEFAULTS.values():
        for k in keys:
            m = to_mpv(k)
            if m:
                out.setdefault(m, "")
    for m, a in MOUSE.items():
        out.setdefault(m, a)
    return out
