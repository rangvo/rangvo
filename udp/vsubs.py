"""Phase 66: subtitles burned into the picture (they show everywhere – WhatsApp, Instagram, a TV without subtitle
support), and the click rings of a screen recording.

Subtitles come from a file (.srt, .vtt, .ass / .ssa – any encoding: UTF-8, or the Windows code page), a track inside
the video (text tracks through libass; picture tracks – DVD / Blu-ray – laid over the video), or the speech itself
(written down on this PC with the speech model of Phase 56). A file is read by the app, shifted if asked, and handed to
FFmpeg as a clean UTF-8 copy in a temporary folder (no trouble with ":" and quotes in Windows paths).

The look (size, colour, outline or a box behind, top or bottom) is libass's force_style; an .ass file keeps its own
styling unless asked. Bengali, Hindi and other scripts are drawn with a font that has them ("Nirmala UI" on Windows,
the Noto fonts elsewhere) – libass shapes them properly.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from .system import NO_WINDOW

SUB_EXTS = {".srt", ".vtt", ".ass", ".ssa"}
TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text", "microdvd"}
PICTURE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "pgssub", "dvdsub"}
SIZES = {"small": 16, "medium": 20, "large": 26, "huge": 34}          # libass units (the SRT play height is 288)
COLOURS = {"white": "FFFFFF", "yellow": "FFE600", "cyan": "5CE1FF", "green": "7CFC00"}
STYLE = {"size": "medium", "colour": "white", "outline": True, "box": False, "position": "bottom", "margin": 18,
         "font": "", "keep_ass_style": True}
_INDIC = re.compile(r"[ऀ-෿]")


class SubError(Exception):
    pass


# --------------------------------------------------------------------------------------------- finding them
def sidecar_files(video: str) -> list[str]:
    """Subtitle files next to a video with its name ("Film.srt", "Film.en.srt", "Film.bn.ass")."""
    folder, name = os.path.split(os.path.abspath(video))
    stem = os.path.splitext(name)[0].lower()
    out = []
    try:
        for f in sorted(os.listdir(folder or ".")):
            base, ext = os.path.splitext(f)
            if ext.lower() in SUB_EXTS and (base.lower() == stem or base.lower().startswith(stem + ".")):
                out.append(os.path.join(folder, f))
    except OSError:
        pass
    return out


def tracks(video: str) -> list[dict]:
    """Subtitle tracks inside the file: [{index (among subtitle tracks), codec, language, title, picture}]."""
    from .tools import ffprobe_exe
    exe = ffprobe_exe()
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "s", "-show_entries",
                            "stream=index,codec_name:stream_tags=language,title", "-of", "json", video],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           creationflags=NO_WINDOW)
        streams = json.loads(r.stdout or "{}").get("streams", [])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    out = []
    for n, s in enumerate(streams):
        codec = s.get("codec_name", "")
        tags = s.get("tags", {}) or {}
        out.append({"index": n, "codec": codec, "language": tags.get("language", ""), "title": tags.get("title", ""),
                    "picture": codec in PICTURE_CODECS})
    return out


def track_label(t: dict) -> str:
    lang = t.get("language") or "unknown language"
    kind = "picture subtitles" if t.get("picture") else t.get("codec", "")
    title = f" – {t['title']}" if t.get("title") else ""
    return f"Track {t['index'] + 1}: {lang}{title} ({kind})"


# ------------------------------------------------------------------------------------------------- reading
def read_text(path: str) -> str:
    raw = open(path, "rb").read()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


_SRT_TIME = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")
_VTT_TIME = re.compile(r"(?:(\d{1,2}):)?(\d{2}):(\d{2})\.(\d{3})")
_ASS_TIME = re.compile(r"^(Dialogue:\s*[^,]*,)(\d+:\d{2}:\d{2}\.\d{2}),(\d+:\d{2}:\d{2}\.\d{2}),", re.M)


def _fmt_srt(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_ass(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def vtt_to_srt(text: str) -> str:
    """WebVTT → SubRip (cue settings and tags left out; the numbering made)."""
    out, n = [], 0
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    for b in blocks:
        lines = [ln for ln in b.strip("\n").split("\n")]
        i = next((k for k, ln in enumerate(lines) if "-->" in ln), -1)
        if i < 0:
            continue
        a, _sep, rest = lines[i].partition("-->")
        ta, tb = _VTT_TIME.search(a), _VTT_TIME.search(rest)
        if not ta or not tb:
            continue

        def sec(m):
            return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000
        body = "\n".join(re.sub(r"<[^>]+>", "", ln) for ln in lines[i + 1:]).strip()
        if not body:
            continue
        n += 1
        out.append(f"{n}\n{_fmt_srt(sec(ta))} --> {_fmt_srt(sec(tb))}\n{body}\n")
    return "\n".join(out)


def shift_srt(text: str, secs: float) -> str:
    def f(m):
        t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4).ljust(3, "0")) / 1000
        return _fmt_srt(t + secs)
    return _SRT_TIME.sub(f, text)


def shift_ass(text: str, secs: float) -> str:
    def t(s):
        h, m, rest = s.split(":")
        return int(h) * 3600 + int(m) * 60 + float(rest)

    def f(m):
        return f"{m.group(1)}{_fmt_ass(t(m.group(2)) + secs)},{_fmt_ass(t(m.group(3)) + secs)},"
    return _ASS_TIME.sub(f, text)


def cue_count(text: str, kind: str) -> int:
    if kind in (".ass", ".ssa"):
        return len(_ASS_TIME.findall(text))
    return len(re.findall(r"-->", text))


def prepare_file(path: str, folder: str, shift: float = 0.0) -> tuple[str, str]:
    """A clean UTF-8 copy for FFmpeg in `folder` (VTT made SRT, times shifted). Returns (copy, all its text)."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUB_EXTS:
        raise SubError("Choose a subtitle file: .srt, .vtt, .ass or .ssa")
    try:
        text = read_text(path)
    except OSError as e:
        raise SubError(f"Can't read {os.path.basename(path)}: {e.strerror or e}") from None
    if ext == ".vtt":
        text, ext = vtt_to_srt(text), ".srt"
    if shift:
        text = shift_ass(text, shift) if ext in (".ass", ".ssa") else shift_srt(text, shift)
    if not cue_count(text, ext):
        raise SubError(f"{os.path.basename(path)} has no subtitles in it (or isn't a subtitle file)")
    out = os.path.join(folder, "subs" + ext)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return out, text


# ---------------------------------------------------------------------------------------------------- look
def default_font(text: str = "") -> str:
    """A font with the script of the subtitles (libass falls back by itself too, but a good first choice keeps
    Bengali / Hindi letters shaped and the same size as the rest)."""
    indic = bool(_INDIC.search(text or ""))
    if os.name == "nt":
        return "Nirmala UI" if indic else "Arial"
    return "Noto Sans Bengali" if indic and re.search(r"[ঀ-৿]", text) else (
        "Noto Sans Devanagari" if indic else "DejaVu Sans")


def _ass_colour(hex_rgb: str, alpha: int = 0) -> str:
    h = (hex_rgb or "FFFFFF").lstrip("#").upper()
    if not re.fullmatch(r"[0-9A-F]{6}", h):
        h = "FFFFFF"
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}"


PLAY_H = 288                                   # the sizes above are for this play height (as libass does SRT)


def _style_line(name: str, style: dict, text: str = "") -> str:
    s = {**STYLE, **(style or {})}
    colour = COLOURS.get(s["colour"], s["colour"])
    size = SIZES.get(s["size"], s["size"] if isinstance(s["size"], (int, float)) else 20)
    if s.get("box"):
        border, outline, shadow, oc, bc = 3, 1.0, 0, _ass_colour("000000", 0x50), _ass_colour("000000", 0x50)
    elif s.get("outline", True):
        border, outline, shadow, oc, bc = 1, 1.6, 0.6, _ass_colour("000000"), _ass_colour("000000", 0x80)
    else:
        border, outline, shadow, oc, bc = 1, 0, 0.8, _ass_colour("000000"), _ass_colour("000000", 0x80)
    align = 8 if s["position"] == "top" else 2
    return (f"Style: {name},{s.get('font') or default_font(text)},{size},{_ass_colour(colour)},&H000000FF,{oc},{bc},"
            f"0,0,0,0,100,100,0,0,{border},{outline},{shadow},{align},20,20,{int(s.get('margin', 18))},1")


_ASS_HEAD = ("[Script Info]\nScriptType: v4.00+\nPlayResX: {w}\nPlayResY: {h}\nScaledBorderAndShadow: yes\n"
             "WrapStyle: 0\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
             "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
             "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n{styles}\n\n[Events]\n"
             "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")


def srt_to_ass(text: str, style: dict | None = None, aspect: float = 16 / 9) -> str:
    """SubRip → ASS with the chosen look (libass draws ASS with full text shaping – Bengali, Hindi…)."""
    events = []
    for b in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = b.strip("\n").split("\n")
        i = next((k for k, ln in enumerate(lines) if "-->" in ln), -1)
        if i < 0:
            continue
        a, _sep, rest = lines[i].partition("-->")
        ta, tb = _SRT_TIME.search(a), _SRT_TIME.search(rest)
        if not ta or not tb:
            continue

        def sec(m):
            return (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
                    + int(m.group(4).ljust(3, "0")) / 1000)
        body = "\n".join(lines[i + 1:]).strip()
        if not body:
            continue
        body = body.replace("{", "(").replace("}", ")")          # (braces would start ASS tags)
        body = re.sub(r"<(/?)([biu])>", lambda m: "{\\" + m.group(2).lower() + ("0}" if m.group(1) else "1}"),
                      body, flags=re.I)                         # <b> <i> <u> → ASS bold / italic / underline
        body = re.sub(r"<[^>]+>", "", body).replace("\n", "\\N")
        events.append(f"Dialogue: 0,{_fmt_ass(sec(ta))},{_fmt_ass(sec(tb))},Default,,0,0,0,,{body}")
    h = PLAY_H
    w = int(round(h * (aspect or 16 / 9)))
    return _ASS_HEAD.format(w=w, h=h, styles=_style_line("Default", style, text)) + "\n".join(events) + "\n"


def restyle_ass(text: str, style: dict | None = None) -> str:
    """An .ass file with every style replaced by the chosen look (names kept, so its lines still find them)."""
    def rep(m):
        return _style_line(m.group(1).strip(), style, text)
    return re.sub(r"^Style:\s*([^,]+),.*$", rep, text, flags=re.M)


def _esc(path: str) -> str:
    """A path inside an FFmpeg filter argument (Windows drive colons and quotes escaped)."""
    p = path.replace("\\", "/")
    return p.replace(":", "\\:").replace("'", "\\'")


def make_ass(sub_path: str, folder: str, style: dict | None = None, shift: float = 0.0,
             aspect: float = 16 / 9) -> tuple[str, int]:
    """The subtitles as the ASS file that is burned in. Returns (file, number of lines)."""
    copy, text = prepare_file(sub_path, folder, shift)
    s = {**STYLE, **(style or {})}
    if copy.endswith((".ass", ".ssa")):
        out_text = text if s.get("keep_ass_style", True) else restyle_ass(text, s)
    else:
        out_text = srt_to_ass(text, s, aspect)
    out = os.path.join(folder, "burn.ass")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(out_text)
    return out, out_text.count("\nDialogue:")


def extract_track(video: str, track: dict, folder: str) -> str:
    """A text track from inside the video as a file (SubRip, or ASS when it is ASS) – then styled like a file."""
    from .tools import ffmpeg_exe
    ext = ".ass" if track.get("codec") in ("ass", "ssa") else ".srt"
    out = os.path.join(folder, "track" + ext)
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", video, "-map", f"0:s:{int(track['index'])}",
                        out], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                       creationflags=NO_WINDOW)
    if r.returncode or not os.path.exists(out):
        raise SubError("That subtitle track couldn't be read: " + (r.stderr or "").strip()[-200:])
    return out


def filter_for(sub: dict) -> tuple[str, bool]:
    """The video filter that burns them in: (filter, needs filter_complex with an overlay).
    sub: {"ass": file} (text subtitles, already styled) or {"track": n, "picture": True} (DVD / Blu-ray pictures)."""
    if sub.get("picture"):
        return f"[0:v][0:s:{int(sub['track'])}]overlay=(W-w)/2:(H-h)", True
    return f"ass=filename='{_esc(sub['ass'])}':shaping=complex", False


# -------------------------------------------------------------------------------------- from the speech
def from_speech(video: str, out_srt: str, model: str = "base", language: str = "", translate: bool = False,
                progress=None, stop=None) -> tuple[str, str, int]:
    """Write the speech down as an .srt next to the video (kept – it can be corrected and used again).
    Returns (file, language found, cues)."""
    from . import vsmart
    if not vsmart.available():
        raise SubError("Subtitles from speech need the speech engine – run setup.bat again")
    if not vsmart.have_model(model):
        vsmart.get_model(model, (lambda d, t: progress and progress(0.15 * d / max(1, t))), stop)
    audio = vsmart.read_sound(video, 0.0, 10 ** 7)
    if progress:
        progress(0.2)
    segs, lang = vsmart.transcribe(audio, model, language, translate,
                                   (lambda f: progress and progress(0.2 + 0.8 * f)), stop)
    cue_list = vsmart.cues(segs)
    if not cue_list:
        raise SubError("No speech was heard in this video")
    with open(out_srt, "w", encoding="utf-8", newline="\n") as f:
        f.write(vsmart.srt(cue_list))
    return out_srt, lang, len(cue_list)


# ------------------------------------------------------------------------------- the click rings of a recording
CLICK_COLOURS = {"left": "FFC400", "right": "4F8CFF", "middle": "33D17A"}


def _circle(r: float) -> str:
    """A circle as an ASS drawing, in positive coordinates (0 … 2r – libass places a drawing by its box from 0,0)."""
    k = r * 0.5523
    c = r

    def p(x, y):
        return f"{c + x:.1f} {c + y:.1f}"
    return (f"m {p(0, -r)} b {p(k, -r)} {p(r, -k)} {p(r, 0)} b {p(r, k)} {p(k, r)} {p(0, r)} "
            f"b {p(-k, r)} {p(-r, k)} {p(-r, 0)} b {p(-r, -k)} {p(-k, -r)} {p(0, -r)}")


def clicks_ass(clicks: list[tuple[float, int, int, str]], width: int, height: int, size: float = 0.0,
               duration: float = 0.6) -> str:
    """An ASS file with a ring that grows and fades where each click was: clicks = [(seconds, x, y, button)] in
    the video's own pixels. Rings off the picture are left out."""
    r = size or max(18.0, min(width, height) * 0.035)
    head = ("[Script Info]\nScriptType: v4.00+\n"
            f"PlayResX: {width}\nPlayResY: {height}\nScaledBorderAndShadow: yes\nWrapStyle: 2\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Ring,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    lines = []
    ms = int(duration * 1000)
    for t, x, y, button in sorted(clicks):
        if not (0 <= x < width and 0 <= y < height) or t < 0:
            continue
        col = _ass_colour(CLICK_COLOURS.get(button, CLICK_COLOURS["left"]))
        border = max(3.0, r * 0.2)
        fill = (f"{{\\an5\\pos({x},{y})\\bord0\\shad0\\1c{col}\\1a&H70&\\fscx40\\fscy40"
                f"\\t(0,{ms},\\fscx100\\fscy100\\1a&HFF&)\\p1}}{_circle(r * 0.55)}{{\\p0}}")
        ring = (f"{{\\an5\\pos({x},{y})\\bord{border:.1f}\\shad0\\3c{col}\\1a&HFF&\\3a&H00&\\fscx45\\fscy45"
                f"\\t(0,{ms},\\fscx130\\fscy130\\3a&HFF&)\\p1}}{_circle(r)}{{\\p0}}")
        a, b = _fmt_ass(t), _fmt_ass(t + duration)
        lines.append(f"Dialogue: 1,{a},{b},Ring,,0,0,0,,{fill}")
        lines.append(f"Dialogue: 2,{a},{b},Ring,,0,0,0,,{ring}")
    return head + "\n".join(lines) + "\n"


_CAN: dict = {}


def can_burn() -> bool:
    """FFmpeg has libass (the "ass" filter) – every FFmpeg the app installs does."""
    if "ok" not in _CAN:
        from .tools import ffmpeg_exe
        try:
            r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-filters"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=20, creationflags=NO_WINDOW)
            _CAN["ok"] = bool(re.search(r"^\s*\S+\s+ass\s", r.stdout, re.M))
        except (OSError, subprocess.TimeoutExpired, TypeError):
            _CAN["ok"] = False
    return _CAN["ok"]
