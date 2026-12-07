"""Is the PC busy with something that downloads shouldn't disturb? (Phase 24, point 3.4)

* a full-screen program – a game, a film, a presentation (Windows tells us: SHQueryUserNotificationState);
* one of the programs the user listed (e.g. "valorant.exe, obs64.exe").

Cheap enough to ask every few seconds: one Windows call and one process snapshot.
"""
from __future__ import annotations

import os
import re
import sys

# SHQueryUserNotificationState answers
_QUNS_BUSY = 2                # a full-screen program (not a D3D game)
_QUNS_RUNNING_D3D_FULL_SCREEN = 3
_QUNS_PRESENTATION_MODE = 4
_QUNS_APP = 7                 # a Windows Store app in full screen


def fullscreen_program() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        if state.value not in (_QUNS_BUSY, _QUNS_RUNNING_D3D_FULL_SCREEN, _QUNS_PRESENTATION_MODE, _QUNS_APP):
            return False
        # our own Player in full screen doesn't count (it may be playing a file that is still downloading)
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.windll.user32.GetForegroundWindow(), ctypes.byref(pid))
        return pid.value != os.getpid()
    except Exception:  # noqa: BLE001
        return False


def running_programs() -> set[str]:
    """Lower-case names of the running programs ("chrome.exe" on Windows, "firefox" elsewhere)."""
    if sys.platform == "win32":
        return _windows_processes()
    names = set()
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                        names.add(f.read().strip().lower())
                except OSError:
                    continue
    except OSError:
        pass
    return names


def _windows_processes() -> set[str]:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)          # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return set()
    names = set()
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            names.add(e.szExeFile.lower())
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return names


def program_names(text_or_list) -> list[str]:
    items = text_or_list if isinstance(text_or_list, list) else re.split(r"[,;\n]+", text_or_list or "")
    out = []
    for p in items:
        p = os.path.basename(str(p).strip().strip('"').replace("\\", "/")).lower()
        if p:
            out.append(p)
    return out


def busy_reason(settings, running=None, fullscreen=None) -> str:
    """Why downloads should hold back right now ("" = they shouldn't). `running`/`fullscreen` are for tests."""
    if not settings.busy_enabled:
        return ""
    if settings.busy_fullscreen and (fullscreen_program() if fullscreen is None else fullscreen):
        return "a full-screen program is running"
    wanted = program_names(settings.busy_programs)
    if wanted:
        procs = running_programs() if running is None else running
        for w in wanted:
            if w in procs or (not w.endswith(".exe") and w + ".exe" in procs):
                return f"{w} is running"
    return ""
