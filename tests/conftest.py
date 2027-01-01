"""Shared fixtures: a local HTTP server that behaves like real-world file hosts."""
from __future__ import annotations

import contextlib
import hashlib
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Phase 61: every test run keeps its settings, database and logs in a folder of its own – never the real app-data
# folder (before, a test's settings could be saved over the real ones: the download folder became a temp folder).
if not os.environ.get("UDP_DATA_DIR"):
    import tempfile
    os.environ["UDP_DATA_DIR"] = tempfile.mkdtemp(prefix="udp-tests-")

# Phase 92: no pages made in idle time behind a test's back, no freeze log of tests that block on purpose
# (tests/test_phase92.py turns them on where they are tested)
os.environ.setdefault("UDP_NO_IDLE_BUILD", "1")
os.environ.setdefault("UDP_NO_FREEZE_WATCH", "1")
os.environ.setdefault("UDP_SEARCH_WAITS", "1")             # (Phase 140: scans are searched at once; test_phase140 turns it on)
os.environ.setdefault("UDP_NO_WELCOME", "1")               # (Phase 93: the first-run card waits for a click)
os.environ.setdefault("UDP_LAYERS_SHOWN", "1")             # (31 Dec 2026: "On this page" is closed at first; most tests read its rows)
os.environ.setdefault("UDP_SCAN_REST", "0")                # (Phase 95: no rest between the tests' pretend scans)
os.environ.setdefault("UDP_NO_WEB_SEARCH", "1")            # (Phase 105: DuckDuckGo is never asked by the tests)
# Phase 109.4: no Rangvo icon or message in the owner's tray from a test, and the tests' private channel and
# single-instance lock are their own – a running Rangvo (even hidden in the tray) no longer breaks them
os.environ.setdefault("UDP_NO_TRAY", "1")
os.environ.setdefault("UDP_INSTANCE_TAG", f"tests{os.getpid()}")
os.environ.setdefault("UDP_NO_BROWSER_REGISTER", "1")     # (never the real browser registry keys – Windows)


@pytest.fixture(autouse=True)
def _gc_on_the_gui_thread():
    """Phase 109: as in the app (main.py), once a test has made the Qt application, Python's garbage collector runs
    only on this thread – between tests and from the event loop – never inside a paint or in a worker thread, where
    it destroyed Qt objects that were still in use."""
    yield
    if "PySide6.QtCore" not in sys.modules:
        return
    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication.instance()
    if app is not None:
        from udp.gui import gc_guard
        gc_guard.install(app)
        gc_guard.collect_if_due()


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    """No test's settings stay cached for the next one (Phase 61)."""
    yield
    try:
        from udp import config
        config.reset_cache()
    except Exception:  # noqa: BLE001
        pass

_DATA_CACHE: dict[int, bytes] = {}
_DATA_LOCK = threading.Lock()


def data_for(size: int) -> bytes:
    # Phase 102: under a lock – two downloads asking the test server at the same moment each made their own random
    # bytes, and a file was served half from one, half from the other (test_manager failed now and then)
    with _DATA_LOCK:
        if size not in _DATA_CACHE:
            _DATA_CACHE[size] = os.urandom(size)
        return _DATA_CACHE[size]


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    drops: dict[str, int] = {}       # key -> remaining drops
    requests: list[dict] = []
    lock = threading.Lock()
    pages: dict[str, str] = {}
    static: dict[str, tuple[bytes, str]] = {}    # path -> (bytes, content-type)

    def log_message(self, *a):  # silence
        pass

    def do_GET(self):  # noqa: C901
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        with Handler.lock:
            Handler.requests.append({"path": u.path, "range": self.headers.get("Range"),
                                     "referer": self.headers.get("Referer"),
                                     "cookie": self.headers.get("Cookie"), "ua": self.headers.get("User-Agent")})
        if u.path.startswith("/page/"):
            body = Handler.pages.get(u.path, "").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", q.get("to", "/"))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path.startswith("/status/"):
            code = int(u.path.split("/")[-1])
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path.startswith("/needcookie"):
            if self.headers.get("Cookie") != "session=abc":
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        if u.path in Handler.static:
            data, st_ctype = Handler.static[u.path]
            size = len(data)
            q.setdefault("ctype", st_ctype)
        else:
            size = int(q.get("size", "1000"))
            data = data_for(size)
        allow_range = q.get("range", "1") == "1"
        delay = float(q.get("delay", "0"))
        chunked = q.get("chunked") == "1"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if allow_range and rng and not chunked:
            spec = rng.split("=", 1)[1]
            a, b = spec.split("-")
            start = int(a)
            end = int(b) if b else size - 1
            end = min(end, size - 1)
            if size == 0 or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        body = data[start:end + 1]
        self.send_response(status)
        self.send_header("Content-Type", q.get("ctype", "application/octet-stream"))
        if "cd" in q:
            self.send_header("Content-Disposition", q["cd"])
        if allow_range:
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        # optional connection drop after N bytes (first `drops` times for this key)
        drop_after = int(q.get("drop_after", "0"))
        key = q.get("key", u.path)
        do_drop = False
        if drop_after and status in (200, 206) and len(body) > drop_after:
            with Handler.lock:
                left = Handler.drops.setdefault(key, int(q.get("drops", "1")))
                if left > 0:
                    Handler.drops[key] = left - 1
                    do_drop = True
        try:
            if do_drop:
                self.wfile.write(body[:drop_after])
                self.wfile.flush()
                self.close_connection = True
                import socket
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            step = 64 * 1024
            for i in range(0, len(body), step):
                piece = body[i:i + step]
                if chunked:
                    self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
                else:
                    self.wfile.write(piece)
                if delay:
                    time.sleep(delay)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


@pytest.fixture(scope="session", autouse=True)
def _no_proxy_for_localhost():
    """Libraries that honour *_PROXY variables (requests, used by gallery-dl) must reach the
    local test server directly."""
    for k in ("NO_PROXY", "no_proxy"):
        cur = os.environ.get(k, "")
        os.environ[k] = ",".join(x for x in (cur, "127.0.0.1", "localhost") if x)
    yield


@pytest.fixture(scope="session")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    httpd.handle_error = lambda *a: None
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()


@pytest.fixture()
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "appdata"))
    from udp import config
    config.reset_cache()
    s = config.Settings(download_dir=str(tmp_path / "dl"), max_retries=5, timeout=5)
    s.finder_check_visible = False     # (Phase 105: no quick looks at made-up addresses – tests/test_phase105.py
    s.finder_cache_on = False          #  turns them, and the 7-day list of found files, on where it tests them)
    return s


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory):
    """A real 3-second H.264/AAC MP4 made with FFmpeg."""
    import subprocess
    from udp.tools import ffmpeg_exe
    out = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)],
                   check=True)
    return out



_EXIT = {"status": 0}
_WATCHDOG_S = float(os.environ.get("UDP_TEST_END_WATCHDOG", "60"))


def _ends_early() -> bool:
    """True when this test process is ended by `_end_process` (Phase 109) instead of a normal Python exit."""
    if os.environ.get("UDP_TEST_FULL_EXIT"):
        return False
    return os.environ.get("QT_QPA_PLATFORM") == "offscreen" or any(m in sys.modules for m in ("PySide6.QtCore",
                                                                                            "mpv", "av"))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    _EXIT["status"] = int(exitstatus)
    if _ends_early():
        # Phase 109 (the owner's run of 6 Dec, 13:14): one test process was still alive 5 minutes after its last
        # test. From here it has seconds of work left (the summary, then `_end_process`); if it is still running a
        # minute later, every thread's stack is written to stderr – it shows where it hangs – and the process ends.
        # (trylast: after pytest's own clean-up of old temp folders, which once took over a minute on the owner's
        #  PC – run_tests.bat now gives each file a temp folder of its own, so there is little left to clean.)
        import faulthandler
        with contextlib.suppress(Exception):
            faulthandler.dump_traceback_later(_WATCHDOG_S, exit=True, file=os.dup(2))


def _end_process(status: int) -> None:
    """End this test process now with pytest's result. Windows: TerminateProcess – os._exit there still runs every
    library's unload code (Qt's, mpv's, FFmpeg's) with their threads already killed and the Qt application never
    deleted, which crashed after the last test (Phase 109)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        with contextlib.suppress(Exception):
            k32 = ctypes.windll.kernel32
            # (the handle types must be declared: by default ctypes passes 32 bits and the 64-bit "this process"
            # handle arrived cut short – TerminateProcess refused it and os._exit crashed as before)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
            k32.TerminateProcess.restype = wintypes.BOOL
            k32.TerminateProcess(k32.GetCurrentProcess(), int(status) & 0xFFFFFFFF)
    os._exit(status)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """Phase 101: with Qt's "offscreen" display plugin (tests without a screen) the run ends here, after pytest has
    written everything – that plugin sometimes crashes while freeing a window's drawing buffer as Python exits
    (seen in test_phase25, 2.59.0 too).
    Phase 109: the same for every test file that loaded Qt, mpv or PyAV, on any display – 27 test files passed every
    test and then crashed while Python closed (editors, players and painters the tests leave open, torn down after
    Qt). The results are complete by then; the app itself closes in order (main.py). UDP_TEST_FULL_EXIT=1 lets
    Python close normally (to look at that exit on purpose)."""
    if _ends_early():
        sys.stdout.flush()
        sys.stderr.flush()
        _end_process(_EXIT["status"])
