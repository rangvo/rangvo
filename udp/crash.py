"""Phase 77 – crash reports, kept on this PC (nothing is sent anywhere).

* Python errors nobody caught were already written to udp.log (Phase 26 / 61). What was missing: a crash *inside*
  native code (PyMuPDF, Qt, OpenCV, the OCR / speech engines) ends the process without a word. `start()` turns on
  Python's faulthandler, which writes the stack of the thread that crashed to `crash/native-<pid>.txt` at that moment
  (never of all threads – see ALL_THREADS), and leaves `crash/running.json` while the app runs; `step()` notes what
  Rangvo did last in `crash/steps.txt`. `clean_exit()` removes all three.
* At the next start `check_last_run()` finds them: a native crash, or an end without a clean exit (killed, power
  cut) – and makes a report (`crash/report-<time>.txt`: version, Windows, Python / Qt, the crash stacks, what Windows
  itself wrote down about it – the name of the library that crashed –, the last steps and lines of udp.log), with the user's home folder written as "~" (it contains the Windows user name).
* `tester_report()` – for testers of the 0.9 Preview: one zip with the version, this PC's summary, the settings
  (anything like a key, token or password left out), udp.log and the crash reports – the tester decides whether to
  send it.
"""
from __future__ import annotations

import faulthandler
import json
import os
import platform
import re
import sys
import time
import zipfile
from pathlib import Path

KEEP = 10                                    # the newest reports kept
# Phase 132 – why only the thread that crashed is written down. On Windows faulthandler sees EVERY exception first, also
# the harmless ones a library throws and catches itself (mpv's Lua scripts: a dozen when the Player is made). With
# all_threads=True it then walked through the stacks of all threads while they went on running – and read memory that
# was just being freed: the crash writer itself ended Rangvo. All 8 native reports of 26 Nov – 18 Dec 2026 end like
# that: "access violation" and not one line after it, which Python writes only when it crashes while it is writing.
ALL_THREADS = False                          # faulthandler.enable(all_threads=…)
KEEP_STEPS = 12
_fault_file = None
_steps_file = None
startup_seconds: float | None = None         # set by main.py once the window is up (shown in Health)
# left out of the developer report: config.SECRET_FIELDS and anything named like a secret or an account
_SECRET = re.compile(r"(key|token|password|secret|passphrase|pin|cookie|user|login|email|account)", re.I)
_URL_LOGIN = re.compile(r"(?<=://)[^/@\s]+@")        # a login inside an address (a proxy's user:pass@)


def crash_dir() -> Path:
    from . import paths
    d = paths.data_dir() / "crash"
    d.mkdir(parents=True, exist_ok=True)
    return d


def scrub(text: str) -> str:
    """The home folder (it carries the Windows user name) written as "~"."""
    home = os.path.expanduser("~")
    if home and len(home) > 3:
        # 106.1 (the owner's PC): settings.json writes "C:\\Users\\name" with doubled backslashes – that form
        # slipped through and the report carried the user name; Windows paths also come in any letter case
        forms = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}
        for f in sorted(forms, key=len, reverse=True):
            text = re.sub(re.escape(f), "~", text, flags=re.I if os.name == "nt" else 0)
    return text


def start() -> None:
    """At start-up: native crashes get written down; the running marker says a run is under way."""
    global _fault_file, _steps_file
    d = crash_dir()
    try:
        _fault_file = open(d / f"native-{os.getpid()}.txt", "w", encoding="utf-8")   # noqa: SIM115 (kept open)
        faulthandler.enable(file=_fault_file, all_threads=ALL_THREADS)
    except (OSError, ValueError, RuntimeError):
        _fault_file = None
    try:
        _steps_file = open(d / "steps.txt", "w", encoding="utf-8", buffering=1)      # noqa: SIM115 (kept open)
    except OSError:
        _steps_file = None
    from . import __version__
    try:
        (d / "running.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time(),
                                                    "version": __version__}), encoding="utf-8")
    except OSError:
        pass


def step(what: str) -> None:
    """Phase 132: one short line on what Rangvo does now ("page: video", "player engine started") – for the report
    when it crashes. Never a file name or a text of the user's. Does nothing before start()."""
    f = _steps_file
    if f is None:
        return
    try:
        f.write(f"{time.strftime('%H:%M:%S')} {what}\n")
    except (OSError, ValueError):
        pass


def _last_steps(d: Path) -> str:
    """The end of steps.txt of the run before (the file goes)."""
    p = d / "steps.txt"
    try:
        out = p.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP_STEPS:]
        p.unlink()
    except OSError:
        return ""
    return "\n".join(out)


# ------------------------------------------------------------------ what Windows wrote down (Phase 132)
def windows_note(xml: str) -> dict | None:
    """One "Application Error" entry of Windows' own log: the program, the library that crashed, the code and the
    place in it."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    ns = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
    data = [(x.text or "").strip() for x in root.findall("e:EventData/e:Data", ns)]
    when = root.find("e:System/e:TimeCreated", ns)
    if len(data) < 9:
        return None
    try:
        pid = int(data[8], 0) if data[8].lower().startswith("0x") else int(data[8], 16)
    except ValueError:
        pid = 0
    return {"when": when.get("SystemTime", "") if when is not None else "", "program": data[0], "module": data[3],
            "module_version": data[4], "code": data[6], "offset": data[7], "pid": pid}


def _windows_log(since: float, limit: int = 30) -> list[str]:
    """The "Application Error" entries since then, newest first, as XML – read with Windows' own function (no program
    is started)."""
    import ctypes
    import ctypes.wintypes as wt
    ev = ctypes.WinDLL("wevtapi", use_last_error=True)
    ev.EvtQuery.restype = wt.HANDLE
    ev.EvtQuery.argtypes = [wt.HANDLE, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
    ev.EvtNext.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.DWORD, wt.DWORD,
                           ctypes.POINTER(wt.DWORD)]
    ev.EvtRender.argtypes = [wt.HANDLE, wt.HANDLE, wt.DWORD, wt.DWORD, ctypes.c_void_p, ctypes.POINTER(wt.DWORD),
                             ctypes.POINTER(wt.DWORD)]
    ev.EvtClose.argtypes = [wt.HANDLE]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(since))
    query = f"*[System[Provider[@Name='Application Error'] and TimeCreated[@SystemTime>='{stamp}']]]"
    h = ev.EvtQuery(None, "Application", query, 0x1 | 0x200)          # (a channel, newest first)
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    out = []
    try:
        one, got, used, props = wt.HANDLE(), wt.DWORD(), wt.DWORD(), wt.DWORD()
        while len(out) < limit and ev.EvtNext(h, 1, ctypes.byref(one), 1000, 0, ctypes.byref(got)) and got.value:
            try:
                ev.EvtRender(None, one, 1, 0, None, ctypes.byref(used), ctypes.byref(props))      # (how big?)
                buf = ctypes.create_unicode_buffer(used.value // 2 + 1)
                if ev.EvtRender(None, one, 1, ctypes.sizeof(buf), buf, ctypes.byref(used), ctypes.byref(props)):
                    out.append(buf.value)
            finally:
                ev.EvtClose(one)
    finally:
        ev.EvtClose(h)
    return out


def _windows_says(info: dict) -> str:
    """The library in which the last run crashed, as Windows noted it ("" when it says nothing or isn't Windows)."""
    started = info.get("started")
    if os.name != "nt" or not isinstance(started, (int, float)) or isinstance(started, bool):
        return ""
    import threading
    found: list[dict] = []

    def look():
        try:
            found.extend(n for n in map(windows_note, _windows_log(started)) if n)
        except Exception:  # noqa: BLE001 – a note less, never a start less
            pass
    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(3.0)
    return _pick_note(list(found), info.get("pid"))


def _pick_note(notes: list[dict], pid) -> str:
    n = next((n for n in notes if n["pid"] and n["pid"] == pid), None)
    if n is None:
        return ""
    return (f"{n['program']} crashed in {n['module']} {n['module_version']} (code {n['code']}, at {n['offset']}, "
            f"{n['when'][:19].replace('T', ' ')} UTC)")


def clean_exit() -> None:
    global _fault_file, _steps_file
    d = crash_dir()
    try:
        faulthandler.disable()
    except (RuntimeError, ValueError):
        pass
    if _fault_file is not None:
        try:
            _fault_file.close()
            os.remove(_fault_file.name)
        except OSError:
            pass
        _fault_file = None
    if _steps_file is not None:
        try:
            _steps_file.close()
            os.remove(_steps_file.name)
        except OSError:
            pass
        _steps_file = None
    try:
        (d / "running.json").unlink()
    except OSError:
        pass


def _environment() -> str:
    from . import __version__
    try:
        from PySide6 import __version__ as qt
    except ImportError:
        qt = "?"
    return (f"Rangvo {__version__} · {platform.system()} {platform.release()} {platform.version()} "
            f"({platform.machine()}) · Python {platform.python_version()} · PySide6 {qt}"
            + (" · the packaged program" if getattr(sys, "frozen", False) else " · from source"))


_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} ")   # main.py's "%(asctime)s " at a line's start


def _log_tail(lines: int = 200, since: float | None = None) -> str:
    """The last lines of udp.log. 109.1: with `since` (the run's start), only what that run wrote – before, every
    report carried the same old errors (the 25–26 Nov "document closed" ones, fixed on 28 Nov) and they looked new.
    A log whose lines carry no times can't be told apart by run: then the plain last lines, as before."""
    from . import paths
    log = paths.log_file()
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            text = f.readlines()
    except OSError:
        return "(no udp.log)"
    if not isinstance(since, (int, float)) or isinstance(since, bool):
        return "".join(text[-lines:])
    try:                                           # (the log may have rolled over to udp.log.1 during the run)
        with open(str(log) + ".1", encoding="utf-8", errors="replace") as f:
            text = f.readlines() + text
    except OSError:
        pass
    timed = [i for i, ln in enumerate(text) if _STAMP.match(ln)]
    if not timed:
        return "".join(text[-lines:])
    # (local times written "YYYY-MM-DD HH:MM:SS" sort as text – no date parsing of a 2 MB log at start-up)
    try:
        first = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(since) - 1))
    except (ValueError, OverflowError, OSError):           # (a damaged marker)
        return "".join(text[-lines:])
    start = next((i for i in timed if text[i][:19] >= first), None)
    if start is None:
        return "(nothing was written to udp.log during this run)\n"
    run = text[start:]
    cut = len(run) - lines
    return (f"({cut} earlier line(s) of this run left out)\n" if cut > 0 else "") + "".join(run[-lines:])


# Windows exceptions that are thrown and caught inside a library, which faulthandler still writes down:
# 0xE24C4A02 is LuaJIT's own error (mpv's scripts), 0x8001010D a COM call refused while busy (it's retried).
_HANDLED = {0xE24C4A02, 0x8001010D}
_BLOCK = re.compile(r"^(?=Windows fatal exception:|Fatal Python error:)", re.M)
_CODE = re.compile(r"Windows fatal exception: code (0x[0-9a-fA-F]+)")


# Phase 109: faulthandler marks the thread that crashed ("Current thread", or "Stack" when only that one is written –
# Phase 132) – without it the crash happened in a thread Python doesn't run (mpv's, FFmpeg's or Qt's own).
NOT_PYTHON = ("(No Python stack of the thread that crashed: it most likely happened in a thread outside Python – mpv's, "
              "FFmpeg's or Qt's own.)")


def _in_python(faults: str) -> bool:
    return "Current thread" in faults or "Stack (most recent call first)" in faults


def _real_faults(text: str) -> tuple[str, int]:
    """Drop the handled Windows exceptions from a faulthandler dump: (what's left, how many were dropped)."""
    keep, dropped = [], 0
    for b in _BLOCK.split(text):
        if not b.strip():
            continue
        m = _CODE.match(b.strip())
        if m and int(m.group(1), 16) in _HANDLED:
            dropped += 1
            continue
        keep.append(b)
    return "".join(keep).strip(), dropped


def check_last_run() -> Path | None:
    """At start-up, before start(): did the last run end badly? Returns the new report, or None."""
    d = crash_dir()
    marker = d / "running.json"
    steps = _last_steps(d)
    dumps = [p for p in d.glob("native-*.txt") if p.name != f"native-{os.getpid()}.txt"]
    native, handled = "", 0
    for p in dumps:
        try:
            t = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            t = ""
        t, n = _real_faults(t)
        handled += n
        if t:
            native += f"--- {p.name}\n{t}\n"
        try:
            p.unlink()
        except OSError:
            pass
    if not marker.exists():
        return None
    try:
        info = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    try:
        marker.unlink()
    except OSError:
        pass
    if native and not _in_python(native):
        native += NOT_PYTHON + "\n"
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(info.get("started", time.time())))
    windows = _windows_says(info)
    kind = "crashed" if native or windows else "ended without closing normally (closed by force, a power cut or a crash)"
    text = (f"Rangvo {kind}.\nThe run started {when} (version {info.get('version', '?')}).\n"
            f"{_environment()}\n\n"
            + (f"WHERE IT STOPPED (Python's faulthandler)\n{native}\n" if native else "")
            + (f"WHAT WINDOWS WROTE DOWN\n{windows}\n\n" if windows else "")
            + (f"WHAT RANGVO DID LAST\n{steps}\n\n" if steps else "")
            + (f"({handled} Windows exception(s) that a library caught itself were left out – not a crash.)\n\n"
               if handled else "")
            + f"LAST LINES OF udp.log\n{_log_tail(since=info.get('started'))}")
    stamp = time.strftime('%Y%m%d-%H%M%S')
    out, n = d / f"report-{stamp}.txt", 1
    while out.exists():                       # (two in the same second: neither is lost)
        n += 1
        out = d / f"report-{stamp}-{n}.txt"
    try:
        out.write_text(scrub(text), encoding="utf-8")
    except OSError:
        return None
    _prune(d)
    return out


def _order(p: Path):
    """report-<date>-<time>[-n].txt, oldest first (a plain name sort would put "-2" before the first one)."""
    m = re.match(r"report-(\d{8}-\d{6})(?:-(\d+))?\.txt$", p.name)
    return (m.group(1), int(m.group(2) or 1)) if m else (p.name, 0)


def _prune(d: Path) -> None:
    reports = sorted(d.glob("report-*.txt"), key=_order)
    for p in reports[:-KEEP]:
        try:
            p.unlink()
        except OSError:
            pass


def helper_report(what: str, detail: str, faults: str = "") -> Path | None:
    """Phase 137: the video helper (the Editor's picture and sound, a render, an export) ended by itself or stopped
    answering. Rangvo wasn't harmed – the note says what it was doing, for "Make a report for the developer"."""
    try:
        d = crash_dir()
        faults, _n = _real_faults(faults) if faults else ("", 0)
        if faults and not _in_python(faults):
            faults += "\n" + NOT_PYTHON
        text = (f"Rangvo's video helper {what}. Rangvo itself went on.\n{time.strftime('%Y-%m-%d %H:%M:%S')} · "
                f"{_environment()}\n\n{detail}\n" + (f"\nWHERE IT STOPPED (Python's faulthandler)\n{faults}\n" if faults
                                                      else ""))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out, n = d / f"helper-{stamp}.txt", 1
        while out.exists():
            n += 1
            out = d / f"helper-{stamp}-{n}.txt"
        out.write_text(scrub(text), encoding="utf-8")
        for p in sorted(d.glob("helper-*.txt"), key=lambda p: p.stat().st_mtime)[:-2 * KEEP]:
            p.unlink()
        return out
    except OSError:
        return None


def helper_reports() -> list[Path]:
    return sorted(crash_dir().glob("helper-*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)


def reports() -> list[Path]:
    return sorted(crash_dir().glob("report-*.txt"), key=_order, reverse=True)


def was_crash(report: Path) -> bool:
    try:
        return report.read_text(encoding="utf-8", errors="replace").startswith("Rangvo crashed")
    except OSError:
        return False


def _settings_without_secrets() -> str:
    from . import paths
    try:
        data = json.loads(paths.settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "{}"

    try:
        from .config import SECRET_FIELDS
    except ImportError:
        SECRET_FIELDS = ()

    def clean(v):
        if isinstance(v, dict):
            return {k: ("(left out)" if k in SECRET_FIELDS or _SECRET.search(str(k)) else clean(x))
                    for k, x in v.items()}
        if isinstance(v, list):
            return [clean(x) for x in v]
        if isinstance(v, str):
            return _URL_LOGIN.sub("(left out)@", v)
        return v
    return scrub(json.dumps(clean(data), indent=1, ensure_ascii=False))


def tester_report(out_dir: str, pc_summary: str = "") -> str:
    """A zip for the developer: about.txt (version, this PC), settings.json without secrets, udp.log, the crash
    reports, freezes.log (Phase 92). Returns its path."""
    from . import paths
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"Rangvo-report-{time.strftime('%Y%m%d-%H%M%S')}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.txt", _environment() + ("\nThis PC: " + pc_summary if pc_summary else "") + "\n")
        z.writestr("settings.json", _settings_without_secrets())
        for f in (paths.log_file(), Path(str(paths.log_file()) + ".1")):
            try:
                z.writestr(f.name, scrub(Path(f).read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
        for r in reports() + helper_reports():            # (Phase 137: the video helper's too)
            try:
                z.writestr(f"crash/{r.name}", r.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
        fz = paths.data_dir() / "freezes.log"              # Phase 92: where the window stopped answering
        try:
            z.writestr("freezes.log", scrub(fz.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            pass
    return out
