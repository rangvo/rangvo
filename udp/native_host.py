"""Native messaging: how the browser extension talks to the app (Phase 23).

The browser starts this host itself (Chrome, Edge, Brave, Opera, Firefox), only for our own extension – the
allowed extension IDs are written into the host's manifest – and passes one message on stdin
(4-byte length + JSON). The host hands it to the running app over the private channel (udp/ipc.py) and writes
the reply back. If the app isn't running, it starts it for "add"/"grab"/"show" and waits for it.
No network port is involved: no other program or web page can reach the app this way, and nothing can clash.

The host is the app itself, started with the browser's arguments (main.py checks `is_host_call` before anything
else); from source it is `native_host.bat`, which runs main.py with the venv's Python.

Link mode (Phase 24): the extension also keeps one connection open ({"cmd": "link"} as its first message). That host
attaches to the running app and passes the app's questions ("cookies for this link?") to the extension and the
answers back. If the app isn't running it simply ends; the extension tries again a little later.
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import time

HOST_NAME = "com.udp.desktop"
CHROME_EXTENSION_IDS = ("lnbgbkjeadcheohbkmajdkikkpklblfg",)   # fixed by the "key" in browser_extension/manifest.json
FIREFOX_EXTENSION_ID = "udp@universal-downloader-pro.app"
MAX_MESSAGE = 1_000_000

# where each browser looks for native-messaging hosts (Windows registry, under HKEY_CURRENT_USER)
_WIN_KEYS = {
    "Chrome": r"Software\Google\Chrome\NativeMessagingHosts",
    "Chromium": r"Software\Chromium\NativeMessagingHosts",
    "Edge": r"Software\Microsoft\Edge\NativeMessagingHosts",
    "Brave": r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
    "Vivaldi": r"Software\Vivaldi\NativeMessagingHosts",
    "Firefox": r"Software\Mozilla\NativeMessagingHosts",
}
# Linux / macOS folders (used by tests and by anyone running from source there)
_POSIX_DIRS = {
    "Chrome": "~/.config/google-chrome/NativeMessagingHosts",
    "Chromium": "~/.config/chromium/NativeMessagingHosts",
    "Edge": "~/.config/microsoft-edge/NativeMessagingHosts",
    "Brave": "~/.config/BraveSoftware/Brave-Browser/NativeMessagingHosts",
    "Firefox": "~/.mozilla/native-messaging-hosts",
}


def is_host_call(argv: list[str]) -> bool:
    """Chrome passes "chrome-extension://<id>/"; Firefox passes our manifest's path and the extension id."""
    args = argv[1:]
    return "--native-host" in args or any(a.startswith("chrome-extension://") for a in args) or \
        FIREFOX_EXTENSION_ID in args


# ====================================================================== the host side
def _stdio():
    """Binary stdin/stdout – also in the windowed .exe, where Python leaves sys.stdin/stdout empty."""
    if sys.stdin is not None and sys.stdout is not None:
        return sys.stdin.buffer, sys.stdout.buffer
    import ctypes
    import msvcrt
    k32 = ctypes.windll.kernel32
    fin = msvcrt.open_osfhandle(k32.GetStdHandle(-10), os.O_RDONLY | os.O_BINARY)
    fout = msvcrt.open_osfhandle(k32.GetStdHandle(-11), os.O_WRONLY | os.O_BINARY)
    return os.fdopen(fin, "rb", buffering=0), os.fdopen(fout, "wb", buffering=0)


def read_message(stream) -> dict | None:
    raw = stream.read(4)
    if len(raw) < 4:
        return None
    n = struct.unpack("<I", raw)[0]
    if n > MAX_MESSAGE:
        return None
    data = b""
    while len(data) < n:
        chunk = stream.read(n - len(data))
        if not chunk:
            return None
        data += chunk
    msg = json.loads(data.decode("utf-8"))
    return msg if isinstance(msg, dict) else None


def write_message(stream, msg: dict) -> None:
    data = json.dumps(msg).encode("utf-8")
    stream.write(struct.pack("<I", len(data)) + data)
    stream.flush()


def _launch_app() -> bool:
    from . import paths
    try:
        cfg = json.loads((paths.data_dir() / "native" / "host.json").read_text(encoding="utf-8"))
        cmd = cfg["launch"]
    except (OSError, ValueError, KeyError):
        return False
    from .tools import app_root
    flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0     # DETACHED_PROCESS | NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, creationflags=flags, cwd=str(app_root()),
                         start_new_session=sys.platform != "win32")
        return True
    except OSError:
        return False


def forward(msg: dict, wait: float = 30.0) -> dict:
    """Pass one message to the running app (starting it when needed)."""
    from . import APP_ID, ipc
    cmd = msg.get("cmd")
    if cmd not in ("ping", "add", "grab", "show", "article", "take"):    # ("article": Phase 37, "take": 142)
        return {"error": "unknown request"}
    # (the extension can't claim to be a trusted door, and can't pick a folder outside the download folder)
    msg = {k: v for k, v in msg.items() if not str(k).startswith("_") and k != "folder"}
    reply = ipc.request(msg)
    if reply is not None:
        return reply
    if cmd == "ping":
        return {"app": APP_ID, "running": False}
    if not _launch_app():
        return {"error": "The app isn't running and couldn't be started."}
    end = time.monotonic() + wait
    while time.monotonic() < end:
        time.sleep(0.5)
        pong = ipc.request({"cmd": "ping"}, timeout=2)
        if pong and pong.get("app") == APP_ID:
            return ipc.request(msg) or {"error": "The app didn't answer."}
    return {"error": "The app was started but didn't answer in time."}


def link(fin, fout, first: dict) -> int:
    """Stay between the app and the extension until either side goes away."""
    import queue
    import threading
    from . import ipc
    conn = ipc.connect()
    if conn is None:
        return 0                                           # app not running: the extension retries later
    inbox: queue.Queue = queue.Queue()

    def reader():                                          # (the browser closing ends stdin)
        while True:
            try:
                m = read_message(fin)
            except (ValueError, OSError):
                m = None
            inbox.put(m)
            if m is None:
                return
    threading.Thread(target=reader, daemon=True).start()
    try:
        conn.send_bytes(json.dumps({"cmd": "attach", "browser": str(first.get("browser", ""))[:40]}).encode())
        while True:
            if not conn.poll(1.0):
                try:
                    if inbox.get_nowait() is None:
                        return 0
                except queue.Empty:
                    pass
                continue
            req = json.loads(conn.recv_bytes(MAX_MESSAGE).decode("utf-8"))
            if not isinstance(req, dict) or req.get("cmd") not in ("cookies", "page", "streams", "pick"):
                conn.send_bytes(json.dumps({"id": req.get("id") if isinstance(req, dict) else None,
                                            "error": "unknown request"}).encode())
                continue
            out = {"cmd": req["cmd"], "id": req.get("id"), "url": str(req.get("url", ""))[:8000]}
            if req["cmd"] == "pick":                       # (Phase 142: which Find Files result the file belongs to)
                out["token"] = str(req.get("token", ""))[:80]
            write_message(fout, out)
            end = time.monotonic() + (44.0 if req["cmd"] == "page" else 3.5)   # (the app waits 45 s / 4 s)
            reply = None
            while reply is None and time.monotonic() < end:
                try:
                    m = inbox.get(timeout=max(0.05, end - time.monotonic()))
                except queue.Empty:
                    break
                if m is None:
                    return 0
                if m.get("id") == req.get("id"):
                    reply = m
            conn.send_bytes(json.dumps(reply or {"id": req.get("id"), "error": "no answer"}).encode("utf-8"))
    except (EOFError, OSError, ValueError):
        return 0                                           # the app closed: the extension reconnects later
    finally:
        conn.close()


def run() -> int:
    fin, fout = _stdio()
    while True:
        try:
            msg = read_message(fin)
        except (ValueError, OSError):
            return 1
        if msg is None:
            return 0
        if msg.get("cmd") == "link":
            return link(fin, fout, msg)
        try:
            write_message(fout, forward(msg))
        except OSError:
            return 1


# ====================================================================== registering with the browsers
def _launcher() -> list[str]:
    """How the browser should start the host, and how the host starts the app."""
    from .tools import app_root
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [str(app_root() / "native_host.bat")] if sys.platform == "win32" else \
        [sys.executable, str(app_root() / "main.py"), "--native-host"]


def _app_command() -> list[str]:
    from .tools import app_root
    if getattr(sys, "frozen", False):
        return [sys.executable]
    exe = sys.executable
    if sys.platform == "win32" and exe.lower().endswith("python.exe"):
        exe = exe[:-len("python.exe")] + "pythonw.exe"           # (no console window for the app)
    return [exe, str(app_root() / "main.py")]


def manifests(folder) -> dict[str, str]:
    """Write the two host manifests (Chromium browsers, Firefox) and the host's own settings."""
    from pathlib import Path
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    launcher = _launcher()
    path = launcher[0]
    if len(launcher) > 1:                                  # (POSIX from source: a tiny script with the arguments)
        script = folder / "udp_native_host.sh"
        script.write_text("#!/bin/sh\nexec " + " ".join(f'"{a}"' for a in launcher) + ' "$@"\n')
        script.chmod(0o700)
        path = str(script)
    base = {"name": HOST_NAME, "description": "Rangvo", "path": path, "type": "stdio"}
    chrome = folder / "udp_native_chrome.json"
    chrome.write_text(json.dumps({**base, "allowed_origins": [f"chrome-extension://{i}/"
                                                              for i in CHROME_EXTENSION_IDS]}, indent=2))
    firefox = folder / "udp_native_firefox.json"
    firefox.write_text(json.dumps({**base, "allowed_extensions": [FIREFOX_EXTENSION_ID]}, indent=2))
    (folder / "host.json").write_text(json.dumps({"launch": _app_command()}, indent=2))
    return {"chrome": str(chrome), "firefox": str(firefox)}


last_registered: list[str] = []


def register() -> list[str]:
    """Tell the installed browsers where the host is (per user – no admin rights). Returns the browsers done."""
    from . import paths
    if sys.platform == "win32" and os.environ.get("UDP_NO_BROWSER_REGISTER"):
        # Phase 109.4: the tests set this. Before, every test run that started the app (tests/test_start.py) wrote
        # the owner's REAL browser registry keys and pointed them at the test's temporary folder – his browser's
        # extension then started a hidden Rangvo (the tray icon he saw while the tests ran).
        last_registered[:] = []
        return []
    files = manifests(paths.data_dir() / "native")
    done = []
    if sys.platform == "win32":
        import winreg
        for browser, key in _WIN_KEYS.items():
            target = files["firefox" if browser == "Firefox" else "chrome"]
            try:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + "\\" + HOST_NAME) as k:
                    winreg.SetValueEx(k, "", 0, winreg.REG_SZ, target)
                done.append(browser)
            except OSError:
                continue
        last_registered[:] = done
        return done
    for browser, d in _POSIX_DIRS.items():
        folder = os.path.expanduser(d)
        if not os.path.isdir(os.path.dirname(folder)):     # (that browser isn't installed)
            continue
        os.makedirs(folder, exist_ok=True)
        src = files["firefox" if browser == "Firefox" else "chrome"]
        with open(src, encoding="utf-8") as f:
            data = f.read()
        with open(os.path.join(folder, HOST_NAME + ".json"), "w", encoding="utf-8") as f:
            f.write(data)
        done.append(browser)
    last_registered[:] = done
    return done


def unregister() -> list[str]:
    """Remove the browser link again (uninstall – Phase 26). Returns the browsers it was removed from."""
    done = []
    if sys.platform == "win32":
        import winreg
        for browser, key in _WIN_KEYS.items():
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key + "\\" + HOST_NAME)
                done.append(browser)
            except OSError:
                continue
        return done
    for browser, d in _POSIX_DIRS.items():
        f = os.path.join(os.path.expanduser(d), HOST_NAME + ".json")
        try:
            os.remove(f)
            done.append(browser)
        except OSError:
            continue
    return done
