"""Phase 23 – the browser link through native messaging, a lighter extension, grab filters, safe file names."""
import base64
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("UDP_DATA_DIR", str(d))
    return d


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def app(data_dir):
    """The running app's side: the private channel answering through LocalServer.handle."""
    from udp.server import LocalServer
    got = []
    srv = LocalServer(0, on_add=got.append, on_grab=lambda r: got.append({"grab": r}), on_show=lambda: got.append("show"))
    assert srv.start_ipc()
    srv.got = got
    yield srv
    srv.stop()


def test_private_channel_needs_the_key(app):
    from multiprocessing.connection import Client
    from udp import ipc
    assert ipc.request({"cmd": "ping"})["app"] == "UniversalDownloaderPro"
    addr, family = ipc.address()
    with pytest.raises(Exception):                                   # a program without the key is refused
        Client(addr, family=family, authkey=b"wrong" * 8)
    assert ipc.request({"cmd": "ping"})["app"] == "UniversalDownloaderPro"   # (and the app keeps answering)


def test_requests_and_safe_file_names(app):
    from udp import ipc
    r = ipc.request({"cmd": "add", "urls": ["https://example.com/a.zip", "javascript:alert(1)"],
                     "filename": "..\\..\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\x.exe"})
    assert r == {"ok": True, "count": 1}
    assert app.got[-1]["urls"] == ["https://example.com/a.zip"] and app.got[-1]["filename"] == "x.exe"   # (G1)
    assert ipc.request({"cmd": "add", "urls": ["file:///etc/passwd"]})["error"] == "no valid links"
    assert ipc.request({"cmd": "grab", "url": "https://example.com/", "links": ["https://example.com/x.pdf", "data:x"]})["ok"]
    assert app.got[-1]["grab"]["links"] == ["https://example.com/x.pdf"]
    assert ipc.request({"cmd": "show"})["ok"] and app.got[-1] == "show"
    assert ipc.request({"cmd": "format_disk"})["error"] == "unknown request"


def test_manager_keeps_file_names_inside_the_folder(tmp_path, data_dir):
    from udp.config import Settings
    from udp.db import Database
    from udp.manager import DownloadManager
    m = DownloadManager(Settings(download_dir=str(tmp_path)), Database())
    item = m.add("https://example.com/x", start_now=False, filename="../../evil.bat")
    assert item.filename == "evil.bat"
    m.shutdown()


def test_second_start_hands_over_through_the_private_channel(app):
    from udp.server import send_to_running
    assert send_to_running(0, {"urls": ["https://example.com/b.iso"], "ask": True})
    assert app.got[-1]["urls"] == ["https://example.com/b.iso"]
    assert send_to_running(0, {}) and app.got[-1] == "show"


def test_http_port_is_off_by_default():
    from udp.config import Settings
    assert Settings().http_api is False


def _native(proc_input: dict, env) -> dict:
    data = json.dumps(proc_input).encode()
    out = subprocess.run([sys.executable, str(ROOT / "main.py"), "chrome-extension://lnbgbkjeadcheohbkmajdkikkpklblfg/"],
                         input=struct.pack("<I", len(data)) + data, capture_output=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr[-1000:]
    n = struct.unpack("<I", out.stdout[:4])[0]
    return json.loads(out.stdout[4:4 + n])


def test_the_app_started_by_the_browser_is_a_quiet_messenger(app, data_dir):
    env = dict(os.environ, UDP_DATA_DIR=str(data_dir), PYTHONPATH=str(ROOT))
    assert _native({"cmd": "ping"}, env)["app"] == "UniversalDownloaderPro"
    assert _native({"cmd": "add", "urls": ["https://example.com/c.mp4"]}, env) == {"ok": True, "count": 1}
    assert app.got[-1]["urls"] == ["https://example.com/c.mp4"]


def test_when_the_app_is_closed_the_host_starts_it(data_dir, monkeypatch):
    from udp import native_host
    assert native_host.forward({"cmd": "ping"}) == {"app": "UniversalDownloaderPro", "running": False}
    started = []

    def launch():                                   # stands in for starting the real app
        from udp.server import LocalServer
        srv = LocalServer(0, on_add=started.append)
        threading.Timer(1.0, srv.start_ipc).start()
        return True
    monkeypatch.setattr(native_host, "_launch_app", launch)
    assert native_host.forward({"cmd": "add", "urls": ["https://example.com/d.zip"]}, wait=20) == {"ok": True, "count": 1}
    assert started and started[0]["urls"] == ["https://example.com/d.zip"]


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows register() writes the REAL registry keys of the "
                    "owner's browsers (pointing them at a temp folder); the test is for the Linux/macOS files")
def test_registration_points_the_browsers_to_our_extension_only(data_dir, tmp_path, monkeypatch):
    from udp import native_host
    home = tmp_path / "home"
    (home / ".config" / "google-chrome").mkdir(parents=True)
    (home / ".mozilla").mkdir()
    monkeypatch.setenv("HOME", str(home))
    done = native_host.register()
    assert done == ["Chrome", "Firefox"]                           # (only browsers that are installed)
    chrome = json.loads((home / ".config/google-chrome/NativeMessagingHosts/com.udp.desktop.json").read_text())
    firefox = json.loads((home / ".mozilla/native-messaging-hosts/com.udp.desktop.json").read_text())
    assert chrome["allowed_origins"] == ["chrome-extension://lnbgbkjeadcheohbkmajdkikkpklblfg/"]
    assert firefox["allowed_extensions"] == ["udp@universal-downloader-pro.app"] and firefox["type"] == "stdio"
    assert json.loads((data_dir / "native" / "host.json").read_text())["launch"][-1].endswith("main.py")
    # the fixed Chrome ID really is the one the extension's key gives
    key = json.loads((ROOT / "browser_extension" / "manifest.json").read_text())["key"]
    h = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    assert "".join(chr(ord("a") + int(c, 16)) for c in h) in native_host.CHROME_EXTENSION_IDS
    assert native_host.is_host_call(["x", "chrome-extension://abc/"]) and \
        native_host.is_host_call(["x", "/p/udp_native_firefox.json", "udp@universal-downloader-pro.app"]) and \
        not native_host.is_host_call(["x", "https://example.com/file.zip"])


def test_extension_files():
    m = json.loads((ROOT / "browser_extension" / "manifest.json").read_text())
    assert "nativeMessaging" in m["permissions"] and "content_scripts" not in m   # (registered per site)
    bg = (ROOT / "browser_extension" / "background.js").read_text()
    assert 'const HOST = "com.udp.desktop"' in bg and "registerContentScripts" in bg and "sendNativeMessage" in bg
    ff = json.loads((ROOT / "browser_extension_firefox" / "manifest.json").read_text())
    assert "key" not in ff and "nativeMessaging" in ff["permissions"]
    assert ff["browser_specific_settings"]["gecko"]["strict_min_version"] == "128.0"     # (kept – see PHASES)


def test_grab_text_filter():
    from udp.grabber import text_filter
    t = text_filter("pdf report")
    assert t("https://x/annual report.pdf") and not t("https://x/report.doc")
    t = text_filter("-thumb -icon")
    assert t("https://x/photo.jpg") and not t("https://x/thumb_1.jpg") and not t("https://x/ICON.png")
    t = text_filter(r"re:\.(jpe?g|png)$")
    assert t("https://x/a.JPG") and not t("https://x/a.gif")
    assert text_filter("re:[unclosed")("abc[unclosed") and text_filter("")("anything")


def test_link_grabber_filters_and_saved_filters(qapp, data_dir):
    from udp.config import Settings
    from udp.db import Database
    from udp.grabber import GrabbedLink
    from udp.gui.grabber_tab import GrabberTab
    from udp.manager import DownloadManager
    s = Settings()
    m = DownloadManager(s, Database())
    tab = GrabberTab(m, s)
    tab.links = [GrabbedLink("https://x/report.pdf", "report.pdf", "Documents", "http", "a", size=5_000_000),
                 GrabbedLink("https://x/thumb_1.pdf", "thumb_1.pdf", "Documents", "http", "a", size=1_000),
                 GrabbedLink("https://x/big.zip", "big.zip", "Archives", "http", "a", size=900_000_000)]
    tab._fill()
    visible = lambda: [l.name for r, l in enumerate(tab.links) if not tab.table.isRowHidden(r)]   # noqa: E731
    tab.text.setText("-thumb")
    assert visible() == ["report.pdf", "big.zip"]
    tab.max_mb.setValue(100)
    assert visible() == ["report.pdf"]
    from PySide6.QtWidgets import QInputDialog
    QInputDialog.getText = staticmethod(lambda *a, **k: ("Docs only", True))
    tab._save_preset()
    assert s.grabber_presets[-1]["name"] == "Docs only" and s.grabber_presets[-1]["text"] == "-thumb"
    tab.text.setText("")
    tab.max_mb.setValue(0)
    assert len(visible()) == 3
    tab._use_preset(tab.presets.findText("Docs only"))
    assert visible() == ["report.pdf"]
    m.shutdown()


def _chromium():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return None
    for d in Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers")).glob("chromium-*"):
        return d
    return None


@pytest.mark.skipif(sys.platform == "win32" or _chromium() is None, reason="needs Playwright's Chromium (Linux)")
def test_real_chromium_extension_talks_to_the_app(app, data_dir, tmp_path):
    from playwright.sync_api import sync_playwright
    from udp import native_host
    files = native_host.manifests(data_dir / "native")
    profile = tmp_path / "profile"
    for d in (profile / "NativeMessagingHosts", Path.home() / ".config/chromium/NativeMessagingHosts"):
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(files["chrome"], d / "com.udp.desktop.json")
    ext = ROOT / "browser_extension"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), headless=False, env=env, args=[
            "--headless=new", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=30000)
            assert sw.url.split("/")[2] == "lnbgbkjeadcheohbkmajdkikkpklblfg"
            for _ in range(100):                   # the worker can exist before its script has run (busy machine)
                if sw.evaluate("typeof api") == "function":
                    break
                time.sleep(0.1)
            assert sw.evaluate("api('/ping')")["app"] == "UniversalDownloaderPro"
            assert sw.evaluate("api('/add', {urls: ['https://example.com/e.zip'], ask: false})")["ok"]
            assert app.got[-1]["urls"] == ["https://example.com/e.zip"]
            regs = sw.evaluate("chrome.scripting.getRegisteredContentScripts()")
            assert regs and regs[0]["matches"] == ["http://*/*", "https://*/*"]
            sw.evaluate("chrome.storage.local.set({buttonMode: 'all', sites: 'example.org'})")
            time.sleep(1)
            regs = sw.evaluate("chrome.scripting.getRegisteredContentScripts()")
            assert "*://example.org/*" in regs[0]["excludeMatches"]
            sw.evaluate("chrome.storage.local.set({buttonMode: 'off'})")
            time.sleep(1)
            assert sw.evaluate("chrome.scripting.getRegisteredContentScripts()") == []
        finally:
            ctx.close()
