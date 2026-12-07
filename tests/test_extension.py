"""Loads the real browser extension in Chromium (Playwright) and checks download capture,
media sniffing, popup status and the fallback when the app is not running."""
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from udp.server import LocalServer

pw = pytest.importorskip("playwright.sync_api")
EXT = str(Path(__file__).resolve().parents[1] / "browser_extension")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/file.zip"):
            body, ctype = b"x" * 200000, "application/zip"
        elif self.path.startswith("/video.mp4"):
            body, ctype = b"\0" * 900000, "video/mp4"
        else:
            body = (b'<html><body><a id=dl href="/file.zip">get</a><video src="/video.mp4" autoplay muted></video>'
                    b'<script>document.body.insertAdjacentHTML("beforeend",'
                    b'\'<a href="/js-built/book.epub">book</a><a href="magnet:?xt=urn:btih:abc&dn=x">m</a>\')</script>'
                    b'</body></html>')
            ctype = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if ctype == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="file.zip"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_extension_in_chromium():
    got = []
    api = LocalServer(47123, on_add=got.append, on_grab=got.append)
    if not api.start():
        pytest.skip("port 47123 busy")
    site = ThreadingHTTPServer(("127.0.0.1", 0), H)
    site.daemon_threads = True
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{site.server_address[1]}"
    try:
        with pw.sync_playwright() as p:
            try:
                ctx = p.chromium.launch_persistent_context(
                    tempfile.mkdtemp(), headless=True, channel="chromium", accept_downloads=True,
                    args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}", "--no-proxy-server"])
            except Exception as e:  # noqa: BLE001
                pytest.skip(f"chromium not available: {e}")
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
            ext_id = sw.url.split("/")[2]
            page = ctx.new_page()
            page.goto(base + "/")
            page.click("#dl")
            end = time.time() + 10
            while time.time() < end and not got:
                time.sleep(0.2)
            assert got and got[0]["urls"] == [base + "/file.zip"]
            assert got[0]["referer"] == base + "/"
            end = time.time() + 5                              # (the browser forgets it a moment later – 106.1:
            while True:                                        #  checked at once, a busy PC still showed it)
                left = sw.evaluate("() => new Promise(r => chrome.downloads.search({}, i => r(i.length)))")
                if left == 0 or time.time() > end:
                    break
                time.sleep(0.2)
            assert left == 0                                   # removed from the browser
            found = False
            for attempt in range(3):
                end = time.time() + 5
                while time.time() < end and not found:
                    store = sw.evaluate("() => chrome.storage.session.get(null)")
                    found = any(m["url"].endswith("/video.mp4") for v in store.values() for m in v)
                    time.sleep(0.3)
                if found:
                    break
                # the first video request can race the service worker start-up: load the page again
                page.reload()
            assert found, "video not sniffed"
            # "Grab all links" sends the links of the rendered page (JavaScript-built ones too)
            sw.evaluate("async () => { const [t] = await chrome.tabs.query({url: '*://127.0.0.1/*'});"
                        " return grabTab(t); }")
            grab = [g for g in got if isinstance(g, dict) and g.get("links")]
            assert grab and base + "/js-built/book.epub" in grab[-1]["links"]
            assert any(u.startswith("magnet:") for u in grab[-1]["links"])
            # floating Download button on the video player (IDM-style)
            page.bring_to_front()
            box = page.locator("video").bounding_box()
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.wait_for_timeout(300)
            pos = page.evaluate("() => { const h = document.getElementById('udp-video-button-host');"
                                " if (!h || h.style.display === 'none') return null;"
                                " const r = h.getBoundingClientRect(); return [r.left + 25, r.top + 12]; }")
            assert pos, "video button not shown"
            got.clear()
            page.mouse.move(*pos)
            page.mouse.click(*pos)
            end = time.time() + 5
            while time.time() < end and not got:
                time.sleep(0.1)
            assert got and got[0]["urls"] == [base + "/video.mp4"] and got[0]["referer"] == base + "/"
            # "Download all images on this page"
            got.clear()
            sw.evaluate("async () => { const [t] = await chrome.tabs.query({url: '*://127.0.0.1/*'});"
                        " return grabTab(t, true); }")
            assert got and got[-1]["images"] is True
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{ext_id}/popup.html")
            popup.wait_for_timeout(1200)
            assert "Connected" in popup.inner_text("#status")
            api.stop()
            with page.expect_download(timeout=15000) as dl:   # app closed -> browser keeps it
                page.click("#dl")
            assert os.path.getsize(dl.value.path()) == 200000
            ctx.close()
    finally:
        api.stop()
        site.shutdown()
