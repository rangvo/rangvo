"""Phase 77 – the first-run hardware check: what this PC has (memory, processor, AVX2, graphics, free disk, screen)
and what that means for the app, in plain words – shown in the first-run window (with a suggested set of packs) and
in Settings → Updates & health → Your PC.

Nothing here is sent anywhere; reading the graphics card's name starts one PowerShell command on Windows (in a
thread, with a time limit)."""
from __future__ import annotations

import os
import platform
import shutil
import sys
from dataclasses import dataclass, field


@dataclass
class PC:
    ram_gb: float = 0.0
    cores: int = 0
    cpu: str = ""
    avx2: bool | None = None          # None: couldn't tell
    gpus: list = field(default_factory=list)
    free_gb: float = 0.0
    os: str = ""
    screen: tuple = (0, 0)            # the main screen's size in points (0, 0: not known – no window yet)


def _ram_gb() -> float:
    try:
        if sys.platform == "win32":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 2 ** 30
        if hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except (OSError, ValueError, AttributeError):
        pass
    return 0.0


def _cpu() -> tuple[str, bool | None]:
    name, avx2 = platform.processor() or "", None
    try:
        if sys.platform == "win32":
            import ctypes
            import winreg
            avx2 = bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))   # PF_AVX2_INSTRUCTIONS_AVAILABLE
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                name = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip() or name
        elif os.path.exists("/proc/cpuinfo"):
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
                text = f.read()
            for line in text.splitlines():
                if line.startswith("model name"):
                    name = line.split(":", 1)[1].strip()
                    break
            avx2 = " avx2" in text
    except (OSError, ValueError, AttributeError, ImportError):
        pass
    return name, avx2


DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


def _gpus(timeout: float = 8) -> list[str]:
    """The graphics cards' names from Windows' own device list (Phase 95.1: read from the registry – no PowerShell
    is started; an antivirus took that for a virus's behaviour)."""
    from . import lan_check
    if not lan_check.IS_WIN:
        return []
    names = []
    for k in lan_check._reg_keys(DISPLAY_CLASS):
        if not k.isdigit():
            continue
        v = lan_check._reg_values(f"{DISPLAY_CLASS}\\{k}") or {}
        n = str(v.get("DriverDesc") or "").strip()
        if n and n not in names and "basic display" not in n.lower() and "remote display" not in n.lower():
            names.append(n)
    return names


def _free_gb(path: str) -> float:
    try:
        p = path
        while p and not os.path.exists(p):
            p = os.path.dirname(p)
        return shutil.disk_usage(p or os.path.expanduser("~")).free / 2 ** 30
    except OSError:
        return 0.0


def detect(folder: str = "", gpus: bool = True, screen: tuple = (0, 0)) -> PC:
    """This PC (folder: where downloads go – its drive's free space)."""
    cpu, avx2 = _cpu()
    return PC(ram_gb=round(_ram_gb(), 1), cores=os.cpu_count() or 0, cpu=cpu, avx2=avx2,
              gpus=_gpus() if gpus else [], free_gb=round(_free_gb(folder or os.path.expanduser("~")), 1),
              os=f"{platform.system()} {platform.release()} ({platform.machine()})", screen=tuple(screen))


def advice(pc: PC) -> tuple[list[tuple[str, str]], str]:
    """[(level 'ok' | 'note' | 'warn', text)] and the suggested preset (packs.PRESETS key)."""
    out: list[tuple[str, str]] = []
    preset = "everything"
    gb = round(pc.ram_gb)                 # (an "8 GB" PC reports about 7.8 – part is kept by the graphics / BIOS)
    if pc.ram_gb:
        if pc.ram_gb < 3.5:
            out.append(("warn", f"{gb} GB of memory is very little: the video editor, speech to text and "
                                "the AI reader will be very slow. Reader & PDF or Media suit this PC."))
            preset = "reader_pdf"
        elif pc.ram_gb < 7.5:
            out.append(("note", f"{gb} GB of memory: everything works; long videos in the editor and "
                                "speech to text may be slow."))
            preset = "media"
        else:
            out.append(("ok", f"{gb} GB of memory – enough for everything."))
    if pc.cores:
        if pc.cores < 4:
            out.append(("note", f"{pc.cores} processor cores: converting and exporting video take longer."))
        else:
            out.append(("ok", f"{pc.cores} processor cores."))
    if pc.avx2 is False:
        out.append(("warn", "This processor has no AVX2: speech to text and the PaddleOCR reader may not run (they "
                            "are built for newer processors); Tesseract OCR still works."))
    gpu = " ".join(pc.gpus).lower()
    if any(k in gpu for k in ("nvidia", "geforce", "rtx", "quadro")):
        out.append(("ok", "An NVIDIA graphics card: the converter and the editor's export can use it (NVENC)."))
    elif any(k in gpu for k in ("radeon", "amd")):
        out.append(("ok", "An AMD graphics card: the converter and the editor's export can use it (AMF)."))
    elif "intel" in gpu:
        out.append(("ok", "Intel graphics: the converter and the editor's export can use it (Quick Sync)."))
    if pc.free_gb and pc.free_gb < 5:
        out.append(("warn", f"Only {pc.free_gb:g} GB free on the download drive – videos and engines need room."))
    elif pc.free_gb and pc.free_gb < 20:
        out.append(("note", f"{pc.free_gb:g} GB free on the download drive."))
    w, h = pc.screen
    if w and (w < 1280 or h < 700):
        out.append(("note", f"A small screen ({w} × {h}): some tools are tight – the window can scroll."))
    return out, preset


def summary(pc: PC) -> str:
    """One line: "16 GB memory · 8 cores · AVX2 · NVIDIA GeForce … · 120 GB free"."""
    bits = []
    if pc.ram_gb:
        bits.append(f"{round(pc.ram_gb)} GB memory")
    if pc.cores:
        bits.append(f"{pc.cores} cores")
    if pc.avx2 is not None:
        bits.append("AVX2" if pc.avx2 else "no AVX2")
    if pc.gpus:
        bits.append(", ".join(pc.gpus[:2]))
    if pc.free_gb:
        bits.append(f"{pc.free_gb:g} GB free")
    return " · ".join(bits)
