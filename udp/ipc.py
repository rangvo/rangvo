"""Private channel to the running app – for a second start of the app and for the browser's native-messaging host.

Windows: a named pipe (\\\\.\\pipe\\UniversalDownloaderPro-<user>); elsewhere a Unix socket in the data folder.
Both sides prove they know a secret key (32 random bytes in the user's own data folder, `ipc.key`) before a
single byte of a request is read – Python's multiprocessing.connection does this with a mutual HMAC challenge,
so neither another user nor a program squatting on the pipe name can talk to the app or pose as it.
Messages are small dicts: {"cmd": "ping" | "add" | "grab" | "show" | "list" | …} → a dict reply.
One kind of connection stays open: {"cmd": "attach"} from a native-messaging host the browser keeps running. The
app then sends requests *down* that connection (e.g. "cookies for this link?") and the host answers them with the
extension's reply – see udp/browser_link.py (Phase 24).
"""
from __future__ import annotations

import getpass
import logging
import os
import secrets
import sys
import threading

log = logging.getLogger(__name__)
MAX_MESSAGE = 2_000_000


def _key() -> bytes:
    from . import paths
    f = paths.data_dir() / "ipc.key"
    try:
        data = f.read_bytes()
        if len(data) >= 32:
            return data
    except OSError:
        pass
    data = secrets.token_bytes(32)
    tmp = f.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, f)
    return data


def instance_tag() -> str:
    """Phase 109.4: "" for the app; the tests set UDP_INSTANCE_TAG so their private channel and single-instance lock
    are their own. Before, a test used the real app's pipe name: with Rangvo running (even hidden in the tray,
    started by the browser) the tests failed with "WinError 5 Access is denied", and a test could talk to the real
    app."""
    tag = os.environ.get("UDP_INSTANCE_TAG", "")
    return "".join(c for c in tag if c.isalnum())[:40]


def address() -> tuple[str, str]:
    """(address, family) for multiprocessing.connection."""
    from . import APP_ID, paths
    if sys.platform == "win32":
        try:
            user = getpass.getuser()
        except Exception:  # noqa: BLE001
            user = "user"
        safe = "".join(c for c in user if c.isalnum() or c in "-_") or "user"
        tag = instance_tag()
        return rf"\\.\pipe\{APP_ID}-{safe}" + (f"-{tag}" if tag else ""), "AF_PIPE"
    return str(paths.data_dir() / "ipc.sock"), "AF_UNIX"


class IpcServer:
    """Answers requests from the same user's programs in a background thread: handler(dict) -> dict."""

    def __init__(self, handler, attach=None):
        self.handler = handler
        self.attach = attach                    # attach(conn, msg): takes over a connection that stays open
        self.listener = None
        self.thread: threading.Thread | None = None
        self._stopping = False

    def start(self) -> bool:
        from multiprocessing.connection import Listener
        addr, family = address()
        if family == "AF_UNIX":
            try:
                os.remove(addr)                     # (left over from a crash; a live app answers ping first)
            except OSError:
                pass
        try:
            self.listener = Listener(addr, family=family, authkey=_key())
        except OSError as e:
            log.warning("private channel not available: %s", e)
            return False
        if family == "AF_UNIX":
            try:
                os.chmod(addr, 0o600)
            except OSError:
                pass
        self.thread = threading.Thread(target=self._serve, daemon=True, name="udp-ipc")
        self.thread.start()
        return True

    def _serve(self):
        while not self._stopping:
            try:
                conn = self.listener.accept()
            except Exception as e:  # noqa: BLE001 – a client that failed the key check, or stop()
                if self._stopping:
                    return
                log.debug("ipc: refused a connection (%s)", e.__class__.__name__)
                continue
            if self._stopping:                          # (the wake-up from stop())
                conn.close()
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            if not conn.poll(10):
                return
            data = conn.recv_bytes(MAX_MESSAGE)
            import json
            msg = json.loads(data.decode("utf-8"))
            if isinstance(msg, dict) and msg.get("cmd") == "attach" and self.attach is not None:
                self.attach(conn, msg)
                conn = None                     # (kept open by its new owner)
                return
            reply = self.handler(msg) if isinstance(msg, dict) else {"error": "bad request"}
            conn.send_bytes(json.dumps(reply).encode("utf-8"))
        except Exception as e:  # noqa: BLE001
            log.debug("ipc: request failed: %s", e)
            try:
                conn.send_bytes(b'{"error": "request failed"}')
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
        finally:
            if conn is not None:
                conn.close()

    def stop(self):
        self._stopping = True
        if self.listener is not None:
            self._wake()                                # (first: the name / socket file still exists)
            try:
                self.listener.close()
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
            self.listener = None
        t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(3)

    @staticmethod
    def _wake() -> None:
        """Phase 109.4: the thread waiting in accept() kept waiting after stop() – on Windows it holds a pipe of its
        own that listener.close() leaves open, so the channel's name stayed taken and starting it again in the same
        program was refused ("WinError 5 Access is denied": tests/test_phase23 and 24 start one per test; only the
        first test of each file passed). Connecting once ends that wait; the thread sees it is stopping."""
        addr, family = address()
        try:
            if family == "AF_PIPE":
                with open(addr, "r+b", buffering=0):
                    pass
            else:
                import socket
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(2)
                    s.connect(addr)
        except OSError:
            pass


def connect():
    """An open connection to the running app (for the host's "attach"), or None if it isn't running."""
    from multiprocessing.connection import Client
    addr, family = address()
    if family == "AF_UNIX" and not os.path.exists(addr):
        return None
    try:
        return Client(addr, family=family, authkey=_key())
    except Exception:  # noqa: BLE001
        return None


def request(msg: dict, timeout: float = 15.0) -> dict | None:
    """Send one request to the running app. None if it isn't running (or isn't really our app)."""
    import json
    from multiprocessing.connection import Client
    addr, family = address()
    if family == "AF_UNIX" and not os.path.exists(addr):
        return None
    result: dict = {}

    def talk():
        try:
            conn = Client(addr, family=family, authkey=_key())
        except Exception as e:  # noqa: BLE001 – not running, or the key check failed
            result["error"] = e
            return
        try:
            conn.send_bytes(json.dumps(msg).encode("utf-8"))
            if conn.poll(timeout):
                result["reply"] = json.loads(conn.recv_bytes(MAX_MESSAGE).decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            result["error"] = e
        finally:
            conn.close()
    t = threading.Thread(target=talk, daemon=True)
    t.start()
    t.join(timeout + 5)                             # (connecting can't hang the caller forever)
    return result.get("reply")
