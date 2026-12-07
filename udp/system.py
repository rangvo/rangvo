"""OS helpers: open files/folders, shutdown/sleep, notifications fallback."""
from __future__ import annotations

import logging
import os
import subprocess
import sys

log = logging.getLogger(__name__)
IS_WIN = sys.platform == "win32"
# hide console windows of child processes (ffmpeg, 7z, shutdown) on Windows
NO_WINDOW = 0x08000000 if IS_WIN else 0


def open_path(path: str) -> bool:
    """Open a file or folder with its Windows program. False when it doesn't exist (any more)."""
    if not path or not os.path.exists(path):
        return False
    if IS_WIN:
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
    return True


def reveal_in_folder(path: str) -> bool:
    """Open Explorer with the file selected (a folder opens itself). False when it doesn't exist (any more) –
    opening the parent folder instead would suggest the file is there."""
    if not path or not os.path.exists(path):
        return False
    if IS_WIN and os.path.isfile(path):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return True
    return open_path(path if os.path.isdir(path) else os.path.dirname(path))


def shutdown_pc(delay_s: int = 60) -> None:
    """Shut down after a delay; the user can cancel with `shutdown /a`."""
    if IS_WIN:
        subprocess.Popen(["shutdown", "/s", "/t", str(delay_s),
                          "/c", "Rangvo: downloads finished"],
                         creationflags=NO_WINDOW)
    else:
        subprocess.Popen(["shutdown", "-h", f"+{max(1, delay_s // 60)}"])


def cancel_shutdown() -> bool:
    """Cancel a shutdown started by shutdown_pc (Phase 26: the window's Cancel button)."""
    try:
        if IS_WIN:
            return subprocess.run(["shutdown", "/a"], creationflags=NO_WINDOW, capture_output=True).returncode == 0
        return subprocess.run(["shutdown", "-c"], capture_output=True).returncode == 0
    except OSError:
        return False


def sleep_pc() -> None:
    if IS_WIN:
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                         creationflags=NO_WINDOW)
    else:
        subprocess.Popen(["systemctl", "suspend"])


def disk_free(path: str) -> int | None:
    import shutil
    p = path
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


# ------------------------------------------------------------ start with Windows
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "UniversalDownloaderPro"


def _launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pyw if os.path.exists(pyw) else sys.executable
    main = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
    return f'"{exe}" "{main}" --minimized'


def set_autostart(enabled: bool) -> bool:
    """Add/remove the app from HKCU Run (no admin rights needed). Windows only."""
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, _RUN_NAME, 0, winreg.REG_SZ, _launch_command())
            else:
                try:
                    winreg.DeleteValue(k, _RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        log.exception("autostart change failed")
        return False


def refresh_links() -> list[str]:
    """7 Dec 2026: the program file is Rangvo.exe now (it was UniversalDownloaderPro.exe). "Start with Windows" and
    the magnet / .torrent link still name the old file after an update – they are pointed at this program again,
    only if they are set and name another one. Returns what was refreshed. Windows only; never asks anything."""
    if not IS_WIN:
        return []
    import winreg
    done = []
    me = _launch_command().split('"')[1].lower()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            v = str(winreg.QueryValueEx(k, _RUN_NAME)[0])
        if me not in v.lower() and set_autostart(True):
            done.append("start with Windows")
    except OSError:
        pass                                                     # (not set: nothing to refresh)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Classes\UniversalDownloaderPro.torrent\shell\open\command") as k:
            v = str(winreg.QueryValueEx(k, "")[0])
        if me not in v.lower() and associate_torrents()[0]:
            done.append("magnet / .torrent")
    except OSError:
        pass
    return done


def associate_torrents() -> tuple[bool, str]:
    """Open magnet: links and .torrent files with this app (per-user, no admin rights).
    Windows may still ask once which app to use if another torrent client claimed them."""
    if not IS_WIN:
        return False, "Only available on Windows"
    import winreg
    cmd = _launch_command().replace(" --minimized", "") + ' "%1"'
    try:
        base = r"Software\Classes"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\magnet") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:Magnet link")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\magnet\shell\open\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, cmd)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\.torrent") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "UniversalDownloaderPro.torrent")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              base + r"\UniversalDownloaderPro.torrent\shell\open\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, cmd)
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)   # refresh Explorer
        except Exception:  # noqa: BLE001
            log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
        return True, ("Done. Magnet links and .torrent files now open in Rangvo. "
                      "If Windows asks which app to use, pick this one and tick 'Always'.")
    except OSError as e:
        return False, f"Could not register: {e}"


# ------------------------------------------------------------ Mark of the Web (Phase 26)
def _clean_for_mark(url: str) -> str:
    """Browsers record where a file came from; without user name/password (and never a local path)."""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(url or "")
    except ValueError:
        return ""
    if p.scheme not in ("http", "https", "ftp"):
        return ""
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    return f"{p.scheme}://{host}{p.path}" + (f"?{p.query}" if p.query else "")


def zone_identifier(url: str = "", referrer: str = "") -> str:
    """The text Windows keeps in a downloaded file's "Zone.Identifier" stream (ZoneId 3 = the internet)."""
    lines = ["[ZoneTransfer]", "ZoneId=3"]
    ref, host = _clean_for_mark(referrer), _clean_for_mark(url)
    if ref:
        lines.append(f"ReferrerUrl={ref}")
    if host:
        lines.append(f"HostUrl={host}")
    return "\r\n".join(lines) + "\r\n"


def mark_from_web(path: str, url: str = "", referrer: str = "") -> bool:
    """Give a downloaded file the Windows "Mark of the Web", exactly like Edge/Chrome/IDM do: SmartScreen then
    checks a downloaded program before it runs, and Word/Excel open downloaded documents in Protected View.
    Only on Windows (NTFS). Never fails a download – returns False when it couldn't be written (FAT32 USB stick…)."""
    if not IS_WIN or not path or not os.path.isfile(path):
        return False
    try:
        with open(path + ":Zone.Identifier", "w", encoding="utf-8", newline="") as f:
            f.write(zone_identifier(url, referrer))
        return True
    except OSError:
        return False


# ------------------------------------------------------------ network type (Phase 26)
def public_networks() -> list[str]:
    """Names of the connected networks Windows calls "Public" (cafés, hotels, college Wi-Fi). [] when none, or
    when it can't be told (not Windows). Phase 95.1: read from Windows' own network list (lan_check) – no
    PowerShell is started (an antivirus took that for a virus's behaviour)."""
    if not IS_WIN:
        return []
    from . import lan_check
    try:
        return lan_check.public_networks()
    except Exception:  # noqa: BLE001 – can't be told: as before, the remote starts
        return []


# ------------------------------------------------------------ one copy of the app (Phase 26)
_instance_lock = None


def claim_single_instance(name: str) -> bool:
    """True for the first copy of the app of this Windows user, False if one is running already. Unlike the private
    channel, this works even when the channel couldn't start – two copies must never share udp.db."""
    global _instance_lock
    if IS_WIN:
        import ctypes

        from .ipc import instance_tag  # (Phase 109.4: the tests' lock is their own)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        tag = instance_tag()
        h = k32.CreateMutexW(None, False, f"Local\\{name}" + (f"-{tag}" if tag else ""))
        if not h:
            return True                                  # (can't tell – don't block the app)
        if ctypes.get_last_error() == 183:               # ERROR_ALREADY_EXISTS
            k32.CloseHandle(ctypes.c_void_p(h))
            return False
        _instance_lock = h
        return True
    import fcntl
    from . import paths
    f = open(paths.data_dir() / "app.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _instance_lock = f
    return True


# ------------------------------------------------------------ Phase 99: the name on Windows notifications
_AUMID_KEY = r"Software\Classes\AppUserModelId"


def register_app_name(app_id: str, name: str, icon: str = "") -> bool:
    """Windows labels a notification with the app's ID ("UniversalDownloaderPro") unless that ID has a display
    name: this gives it one – the app's name and icon (HKCU, this user only; written only when it differs). The ID
    itself stays, so the taskbar pin and the data folders stay the same. No program is started."""
    if not IS_WIN:
        return False
    import winreg
    want = {"DisplayName": name, "IconUri": icon} if icon else {"DisplayName": name}
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _AUMID_KEY + "\\" + app_id, 0,
                                winreg.KEY_READ | winreg.KEY_WRITE) as k:
            for v, data in want.items():
                try:
                    if winreg.QueryValueEx(k, v)[0] == data:
                        continue
                except OSError:
                    pass
                winreg.SetValueEx(k, v, 0, winreg.REG_EXPAND_SZ if v == "IconUri" else winreg.REG_SZ, data)
        return True
    except OSError:
        return False


def unregister_app_name(app_id: str) -> None:
    if not IS_WIN:
        return
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _AUMID_KEY + "\\" + app_id)
    except OSError:
        pass


# ------------------------------------------------------------ uninstall (Phase 26)
def unassociate_torrents() -> None:
    """Undo associate_torrents (only if the magnet / .torrent entries still point to this app)."""
    if not IS_WIN:
        return
    import winreg
    base = r"Software\Classes"

    def ours(key: str) -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + key) as k:
                v = str(winreg.QueryValueEx(k, "")[0]).lower()
                return any(n in v for n in ("universaldownloaderpro", "rangvo.exe", "main.py"))   # (7 Dec 2026)
        except OSError:
            return False

    def delete_tree(key: str) -> None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_ALL_ACCESS) as k:
                subs = []
                i = 0
                while True:
                    try:
                        subs.append(winreg.EnumKey(k, i))
                    except OSError:
                        break
                    i += 1
            for sub in subs:
                delete_tree(key + "\\" + sub)
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except OSError:
            pass
    if ours(r"\magnet\shell\open\command"):
        delete_tree(base + r"\magnet")
    delete_tree(base + r"\UniversalDownloaderPro.torrent")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + r"\.torrent", 0, winreg.KEY_ALL_ACCESS) as k:
            if winreg.QueryValueEx(k, "")[0] == "UniversalDownloaderPro.torrent":
                winreg.DeleteValue(k, "")
    except OSError:
        pass


# ------------------------------------------------------------ updating a Python engine (Phase 95)
def clean_pip_leftovers() -> list[str]:
    """Folders pip left half-removed ("~t_dlp-2026.8.19.dist-info" – an update interrupted while Windows held a
    file) make every later update print "WARNING: Ignoring incompletely removed distribution". They are deleted
    (only "~" folders inside this app's own site-packages). Returns their names."""
    import glob
    import shutil
    import site
    gone = []
    try:
        dirs = list(site.getsitepackages())
    except Exception:  # noqa: BLE001
        dirs = []
    for d in dirs:
        if not os.path.isdir(d) or os.path.abspath(d).lower().find(os.path.abspath(sys.prefix).lower()) != 0:
            continue                                     # (only the app's own environment – never another one)
        for p in glob.glob(os.path.join(d, "~*")):
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
                if not os.path.exists(p):
                    gone.append(os.path.basename(p))
    return gone


def pip_upgrade(dist: str) -> tuple[bool, str]:
    """pip install -U <dist> in the app's environment, with a plain answer: "updated to 1.32.20", "already the
    newest (1.32.19)" or the error – pip's warnings are not shown as if they were the result."""
    import re
    clean_pip_leftovers()
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "--disable-pip-version-check", dist],
                       capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    clean_pip_leftovers()
    if r.returncode != 0:
        err = [ln for ln in out.splitlines() if ln.strip().startswith("ERROR")] or \
            [ln for ln in out.splitlines() if ln.strip()][-1:] or ["pip failed"]
        return False, f"Update failed: {err[-1].strip()[:200]}"
    m = re.search(r"Successfully installed .*?\b" + re.escape(dist) + r"-([0-9][^\s]*)", out, re.I)
    if m:
        return True, f"{dist} updated to {m.group(1)}."
    m = re.search(r"Requirement already satisfied: " + re.escape(dist) + r"\b.*?\(([^)]+)\)", out, re.I)
    return True, f"{dist} is already the newest" + (f" ({m.group(1)})." if m else ".")
