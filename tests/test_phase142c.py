"""Phase 142, step 2 – "Take exactly this": the thing under the mouse, that one and nothing else; the site read through the
browser. The pages below are traps: the wrong file is always one small mistake away."""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from udp import take
from udp.manager import detect_kind
from udp.models import Kind

ROOT = Path(__file__).resolve().parents[1]
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360606060000000050001"
                    "a5f645400000000049454e44ae426082")


def _until(f, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        got = f()
        if got:
            return got
        time.sleep(0.05)
    return f()


# ================================================================== what is fetched (no browser)
def _req(**k):
    return take.clean({"kind": "video", "referer": "https://a.example/feed", "title": "Feed", "browser": "Chrome", **k})


def test_a_known_site_gives_the_videos_own_page_never_the_feed():
    t = take.choose(_req(page="https://www.youtube.com/watch?v=dQw4w9WgXcQ", src="https://cdn.example/low.mp4", name="Song"), detect_kind)
    assert (t.url, t.kind, t.name) == ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", Kind.MEDIA.value, "Song")


def test_a_video_out_of_a_playlist_is_that_video_alone():
    t = take.choose(_req(page="https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ&index=3&t=12s"), detect_kind)
    assert t.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_an_unknown_site_gives_the_file_its_player_shows_under_the_videos_name():
    t = take.choose(_req(page="https://river.example/films", src="https://river.example/f/88121.mp4?t=1", name="Monsoon walk"), detect_kind)
    assert (t.url, t.kind, t.filename) == ("https://river.example/f/88121.mp4?t=1", Kind.HTTP.value, "Monsoon walk.mp4")


def test_a_page_with_only_streams_takes_them_along_so_the_download_can_ask():
    s = [{"url": "https://cdn.example/a.m3u8", "type": "HLS stream"}, {"url": "https://cdn.example/b.m3u8", "type": "HLS stream"}]
    t = take.choose(_req(page="https://river.example/film/1", streams=s), detect_kind)
    assert t.kind == Kind.MEDIA.value and len(t.fields["streams"]) == 2


def test_a_picture_stays_a_picture_and_a_torrent_gets_no_login():
    t = take.choose(_req(kind="image", url="https://i.example/x.jpg", name="Boat", cookies="a=1", cookie_url="https://i.example/x.jpg"), detect_kind)
    assert t.kind == Kind.HTTP.value and t.fields["cookies"] == "a=1"
    t = take.choose(_req(kind="file", url="magnet:?xt=urn:btih:" + "a" * 40, cookies="a=1"), detect_kind)
    assert t.kind == Kind.TORRENT.value and "cookies" not in t.fields


@pytest.mark.parametrize("bad", [{}, {"url": "file:///c:/x"}, {"url": "javascript:alert(1)"}, {"url": 7}, {"page": "chrome://settings"},
                                 {"url": "https://"}])
def test_what_is_no_web_address_is_refused(bad):
    assert take.clean({"kind": "file", **bad}) is None


def test_the_extension_cannot_choose_a_folder_or_send_odd_values():
    r = take.clean({"kind": "nonsense", "url": "https://a.example/x.pdf", "folder": "C:/Windows", "size": "9", "length": -4,
                    "cookies": 5, "more": "yes", "streams": "x", "name": "a\nb"})
    assert "folder" not in r and (r["kind"], r["size"], r["length"], r["cookies"], r["more"], r["streams"], r["name"]) == \
        ("file", 0, 0, "", False, [], "a b")


# ================================================================== a real browser
FEED = """<html><head><title>Feed</title><style>body{margin:0;font:14px sans-serif}article{padding:10px;border:1px solid #ccc;width:700px}
video{width:640px;height:200px;background:#345;display:block}</style></head><body>
<article id=p1><h3>First post</h3><video id=v1 src="/media/one.mp4"></video><a href="https://x.com/ana/status/1111111"><time>1h</time></a></article>
<article id=p2><h3>Second post</h3><video id=v2 src="/media/two.mp4"></video><a href="https://x.com/ben/status/2222222"><time>2h</time></a>
<a href="https://x.com/ben/status/2222222/photo/1">x</a></article></body></html>"""
CARDS = """<html><head><title>Films</title><style>body{margin:0}.c{position:absolute;width:300px;top:20px}.c img{width:300px;height:170px;display:block}
.c i{position:absolute;right:6px;top:140px}</style></head><body>
<div class=c style="left:20px"><a href="https://www.youtube.com/watch?v=AAAAAAAAAAA"><img src="/pic/1.png"><i>1:18</i></a><h3>Boats</h3></div>
<div class=c style="left:340px"><a href="https://www.youtube.com/watch?v=BBBBBBBBBBB"><img src="/pic/2.png"><i>3:42</i></a><h3>Monsoon walk</h3></div>
<div class=c style="left:660px"><a href="/films/fog"><img src="/pic/3.png" alt="Winter fog"><i>2:05</i></a></div>
<div class=c style="left:980px"><a href="/news/7"><img id=news src="/pic/4.png" alt="Bridge"></a><p>10:30</p></div>
<div style="position:absolute;top:300px;left:20px"><a id=pdf href="/files/report.pdf">River survey</a> <a id=dl href="/download?id=5">Download</a>
<a id=wiki href="/wiki/File:Boat.pdf">Boat.pdf</a> <a id=lock href="/private/list.pdf">Members' list</a> <a id=plain href="/about">About us</a>
<button id=btn onclick="document.title='PRESSED'">Download now</button></div>
<div style="position:absolute;top:360px;left:20px"><a id=pic href="/wiki/File:Boat.png"><img id=inlink src="/pic/5.png" style="width:120px;height:90px"></a></div>
<iframe id=f src="{inner}/embed" style="position:absolute;top:460px;left:20px;width:480px;height:240px;border:0"></iframe>
<div id=scroll style="position:absolute;top:300px;left:700px;width:200px;height:100px;overflow:auto"><div style="height:900px">x</div></div>
<div id=host style="position:absolute;top:460px;left:600px"></div><script>
const r=document.getElementById('host').attachShadow({mode:'closed'});r.innerHTML='<a href="/files/hidden.zip" style="display:block;width:200px;height:40px">Archive</a>';
document.addEventListener('click',()=>document.title='CLICKED',true)</script></body></html>"""
EMBED = """<html><head><title>Player</title></head><body style="margin:0"><video src="/media/embedded.mp4" style="width:480px;height:240px;background:#543"></video></body></html>"""
TWINS = """<html><head><title>Two</title></head><body style="margin:0"><video id=a style="width:300px;height:200px"></video>
<video id=b style="width:300px;height:200px"></video></body></html>"""


class _Web(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    heads: list = []

    def log_message(self, *a):
        pass

    def _go(self, body: bool):
        port, path = self.server.server_address[1], self.path.split("?")[0]
        code, ctype, extra = 200, "text/html; charset=utf-8", {}
        data = {"/feed": FEED, "/cards": CARDS.replace("{inner}", f"http://localhost:{port}"), "/embed": EMBED, "/twins": TWINS,
                "/wiki/File:Boat.pdf": "<p>page</p>", "/wiki/File:Boat.png": "<p>page</p>", "/login": "<p>login</p>",
                "/site/": '<h1>Site</h1><script>document.body.insertAdjacentHTML("beforeend",\'<a href="/site/a">a</a>'
                          '<a href="/site/get">get</a><a href="/site/b">b</a>\')</script>',
                "/site/a": '<body><script>document.body.innerHTML=\'<a href="/files/notice.pdf">Notice</a><a href="/site/c">c</a>\'</script>',
                "/site/b": '<a href="/files/form.pdf">Form</a>', "/site/c": '<a href="/files/deep.pdf">Deep</a>'}.get(path)
        if path == "/private/list.pdf":
            code, data, extra = 302, "", {"Location": "/login"}
        elif path == "/download" or path == "/site/get":
            ctype, data, extra = "application/octet-stream", b"z" * 5000, {"Content-Disposition": 'attachment; filename="tables.xlsx"'}
        elif path.startswith("/files/"):
            ctype, data = "application/pdf", b"%PDF-1.4\n" + b"x" * 40000
        elif path.startswith("/pic/"):
            ctype, data = "image/png", PNG
        elif path.startswith("/media/"):
            ctype, data = "video/mp4", b"\0" * 3000
        elif data is None:
            code, data = 404, "no"
        data = data.encode() if isinstance(data, str) else data
        if not body:
            _Web.heads.append(path)
        self.send_response(code)
        for k, v in {"Content-Type": ctype, "Content-Length": str(len(data)), **extra}.items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(data)

    def do_GET(self):
        self._go(True)

    def do_HEAD(self):
        self._go(False)


@pytest.fixture(scope="module")
def web():
    s = ThreadingHTTPServer(("0.0.0.0", 0), _Web)
    s.daemon_threads = True
    s.handle_error = lambda *a: None
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()


@pytest.fixture(scope="module")
def chrome(web, tmp_path_factory):
    """Chromium with the extension, linked to Rangvo's private channel by the real native host."""
    if sys.platform == "win32":
        pytest.skip("the test browser's link to the app is set up for Linux")
    pw = pytest.importorskip("playwright.sync_api")
    from udp import config, native_host
    from udp.server import LocalServer
    tmp = tmp_path_factory.mktemp("pick")
    was = os.environ.get("UDP_DATA_DIR")
    os.environ["UDP_DATA_DIR"] = str(tmp / "appdata")
    config.reset_cache()
    got: list = []
    srv = LocalServer(0, on_add=got.append, on_grab=got.append, on_take=got.append)
    assert srv.start_ipc()
    files = native_host.manifests(tmp / "appdata" / "native")
    profile, ext = tmp / "profile", ROOT / "browser_extension"
    for d in (profile / "NativeMessagingHosts", Path.home() / ".config/chromium/NativeMessagingHosts"):
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(files["chrome"], d / "com.udp.desktop.json")
    with pw.sync_playwright() as p:
        try:
            ctx = p.chromium.launch_persistent_context(
                str(profile), headless=False, viewport={"width": 1320, "height": 760}, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                args=["--headless=new", f"--disable-extensions-except={ext}", f"--load-extension={ext}", "--no-proxy-server"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium not available: {e}")
        assert _until(lambda: srv.browsers.browsers() == ["Chrome"], 30)
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
        yield type("C", (), {"ctx": ctx, "sw": sw, "got": got, "srv": srv})
        ctx.close()
    srv.stop()
    os.environ.pop("UDP_DATA_DIR") if was is None else os.environ.__setitem__("UDP_DATA_DIR", was)
    config.reset_cache()


SHEET = "() => !!document.getElementById('rangvo-pick')"


class _Pointer:
    def __init__(self, c, url):
        self.c, self.page = c, c.ctx.new_page()
        c.got.clear()
        self.page.goto(url)
        self.page.bring_to_front()
        self.start()

    def start(self):
        self.c.sw.evaluate("async () => { const [t] = await chrome.tabs.query({active: true, lastFocusedWindow: true}); await startPick(t); }")
        assert _until(lambda: self.page.evaluate(SHEET), 5)

    def at(self, selector, dx=None, dy=None):
        b = self.page.locator(selector).bounding_box()
        x, y = b["x"] + (b["width"] / 2 if dx is None else dx), b["y"] + (b["height"] / 2 if dy is None else dy)
        self.page.mouse.move(x - 3, y)
        self.page.mouse.move(x, y)
        self.page.wait_for_timeout(120)
        return x, y

    def click(self, selector, shift=False, **k):
        x, y = self.at(selector, **k)
        n = len(self.c.got)
        if shift:
            self.page.keyboard.down("Shift")
        self.page.mouse.click(x, y)
        if shift:
            self.page.keyboard.up("Shift")
        end = time.time() + 6
        while time.time() < end and len(self.c.got) == n:
            self.page.wait_for_timeout(50)
        self.page.wait_for_timeout(200)
        return self.c.got[n:]


@pytest.fixture()
def point(chrome):
    opened = []

    def go(url):
        opened.append(_Pointer(chrome, url))
        return opened[-1]
    yield go
    for o in opened:
        o.page.close()


def test_two_posts_with_a_video_each_give_the_one_pointed_at(point, web):
    p = point(web + "/feed")
    one = p.click("#v2")
    assert len(one) == 1 and one[0]["kind"] == "video" and one[0]["page"].startswith("https://x.com/ben/status/2222222")
    assert one[0]["src"].endswith("/media/two.mp4") and one[0]["name"] == "Second post"
    t = take.choose(one[0], detect_kind)
    assert t.url.startswith("https://x.com/ben/status/2222222") and t.kind == Kind.MEDIA.value


def test_a_picture_of_a_video_gives_that_video_and_the_page_does_not_move(point, web):
    p = point(web + "/cards")
    one = p.click(".c:nth-of-type(2) img")
    assert [r["page"] for r in one] == ["https://www.youtube.com/watch?v=BBBBBBBBBBB"]
    assert (one[0]["kind"], one[0]["name"], one[0]["clock"]) == ("video", "Monsoon walk", "3:42")
    assert p.page.url == web + "/cards" and p.page.title() == "Films"        # (no link opened, no click reached the page)
    p.page.wait_for_timeout(1200)
    assert not p.page.evaluate(SHEET)                                       # one click, one thing: pointing has ended


def test_an_unknown_sites_video_is_known_by_the_length_on_its_picture_a_news_picture_is_a_picture(point, web):
    p = point(web + "/cards")
    a = p.click(".c:nth-of-type(3) img", shift=True)
    b = p.click("#news")
    assert (a[0]["kind"], a[0]["page"], a[0]["name"]) == ("video", web + "/films/fog", "Winter fog")
    assert (b[0]["kind"], b[0]["url"]) == ("image", web + "/pic/4.png")


def test_files_by_their_link_and_shift_takes_several(point, web):
    p = point(web + "/cards")
    a = p.click("#pdf", shift=True)
    b = p.click("#dl", shift=True)
    c = p.click("#host", shift=True, dx=60, dy=20)
    assert (a[0]["url"], a[0]["name"], a[0]["size"]) == (web + "/files/report.pdf", "report.pdf", 40009)
    assert (b[0]["url"], b[0]["name"]) == (web + "/download?id=5", "tables.xlsx")
    assert c[0]["url"] == web + "/files/hidden.zip"                          # inside a closed web component
    assert p.page.evaluate(SHEET) and all(r["more"] for r in a + b + c)
    p.page.keyboard.press("Escape")
    p.page.wait_for_timeout(200)
    assert not p.page.evaluate(SHEET)
    p.page.click("#btn")
    assert p.page.title() in ("PRESSED", "CLICKED")                         # the page works as before


@pytest.mark.parametrize("what", ["#wiki", "#lock", "#plain", "#btn"])
def test_what_is_no_file_is_said_and_never_sent(point, web, what):
    p = point(web + "/cards")
    x, y = p.at(what)
    p.page.mouse.click(x, y)
    p.page.wait_for_timeout(1200)
    assert p.c.got == [] and p.page.url == web + "/cards" and p.page.title() == "Films"
    assert p.page.evaluate(SHEET)                                           # still pointing: try another


def test_a_small_picture_that_leads_to_a_page_gives_the_picture_itself(point, web):
    one = point(web + "/cards").click("#inlink")
    assert (one[0]["kind"], one[0]["url"]) == ("image", web + "/pic/5.png")


def test_a_player_embedded_from_another_site(point, web):
    p = point(web + "/cards")
    p.at("#pdf")
    one = p.click("#f")
    inner = web.replace("127.0.0.1", "localhost")
    assert one[0]["src"] == inner + "/media/embedded.mp4" and one[0]["page"] == inner + "/embed"
    assert one[0]["referer"] == web + "/cards"
    p.page.wait_for_timeout(1200)
    assert not p.page.evaluate(SHEET) and not next(f for f in p.page.frames if "/embed" in f.url).evaluate(SHEET)


def test_two_silent_players_are_not_guessed(point, web):
    p = point(web + "/twins")
    x, y = p.at("#b")
    p.page.mouse.click(x, y)
    p.page.wait_for_timeout(800)
    assert p.c.got == []


def test_a_box_on_the_page_still_scrolls(point, web):
    p = point(web + "/cards")
    p.at("#scroll")
    p.page.mouse.wheel(0, 200)
    assert _until(lambda: p.page.evaluate("() => document.getElementById('scroll').scrollTop") > 50, 3)


def test_a_tab_that_is_a_picture_itself(point, web):
    one = point(web + "/pic/9.png")
    one.page.mouse.move(300, 300)
    one.page.mouse.click(301, 300)
    assert _until(lambda: one.page.wait_for_timeout(50) or one.c.got, 5)[0]["url"] == web + "/pic/9.png"


def test_the_app_asks_the_browser_comes_forward_and_the_file_knows_its_result(chrome, web):
    chrome.got.clear()
    why = []
    t = threading.Thread(target=lambda: why.append(chrome.srv.browsers.pick(web + "/cards", "abc123")))
    t.start()
    page = _until(lambda: chrome.ctx.pages[0].wait_for_timeout(50) or next((x for x in chrome.ctx.pages if x.url.endswith("/cards")), None), 10)
    assert page
    assert _until(lambda: page.wait_for_timeout(50) or page.evaluate(SHEET), 10)
    t.join(5)
    assert why == [""]
    b = page.locator("#pdf").bounding_box()
    page.mouse.move(b["x"] + 5, b["y"] + 5)
    page.mouse.click(b["x"] + 6, b["y"] + 5)
    r = _until(lambda: page.wait_for_timeout(50) or chrome.got, 6)[0]
    assert (r["token"], r["from_app"], r["more"], r["browser"]) == ("abc123", True, False, "Chrome")
    page.close()


def test_pointing_stays_fast_on_a_long_page(point, web):
    p = point(web + "/feed")
    ms = p.page.evaluate("""() => { for (let i = 0; i < 3000; i++) { const d = document.createElement('div');
        d.innerHTML = '<a href="/x/' + i + '"><span>row</span></a>'; document.body.append(d); } return 1; }""")
    assert ms == 1
    took = p.c.sw.evaluate("""async () => { const [t] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
        const [r] = await chrome.scripting.executeScript({target: {tabId: t.id}, func: () => { const s = performance.now();
          for (let i = 0; i < 40; i++) window.__rangvoPick.thingAt(60 + i * 5, 120 + i * 9); return (performance.now() - s) / 40; }});
        return r.result; }""")
    assert took < 16, took                                                  # (one frame of the screen)


# ================================================================== the site read through the browser
def test_a_site_built_by_scripts_is_read_through_the_browser_and_no_file_starts_there(chrome, web, settings):
    from udp.spider import SpiderOptions, crawl
    res, done = [], []

    def go(read):
        r = crawl(web + "/site/", settings, SpiderOptions(max_depth=1, max_pages=50, delay=0, categories={"Documents"}), read=read)
        (res if read else done).append(r)
    go(None)
    assert [x.url for x in done[0].links] == []                             # without the browser: nothing on that page
    chrome.got.clear()
    t = threading.Thread(target=go, args=(chrome.srv.browsers.read_page,))
    t.start()
    while t.is_alive():
        chrome.ctx.pages[0].wait_for_timeout(100)
    assert {x.url for x in res[0].links} == {web + "/files/notice.pdf", web + "/files/form.pdf"}
    assert res[0].pages_visited <= 4 and chrome.got == []


# ================================================================== the two pages in Rangvo
class _Link:
    def __init__(self):
        self.asked = []

    def browsers(self):
        return ["Chrome"]

    def pick(self, url="", token=""):
        self.asked.append((url, token))
        return ""


@pytest.fixture()
def tab(settings, tmp_path):
    from PySide6.QtWidgets import QApplication
    from udp.db import Database
    from udp.gui.grabber_tab import GrabberTab
    from udp.manager import DownloadManager
    QApplication.instance() or QApplication([])
    m = DownloadManager(settings, Database(tmp_path / "t.db"), autostart_loop=False)
    g = GrabberTab(m, settings)
    g.browser_link = _Link()
    g.resize(1130, 600)
    g.show()
    yield g
    g.close()
    m.shutdown()


def _pump(until, seconds=20.0):
    from PySide6.QtWidgets import QApplication
    end = time.time() + seconds
    while time.time() < end and not until():
        QApplication.processEvents()
        time.sleep(0.01)
    return until()


def _file(web, **k):
    return take.clean({"kind": "file", "url": web + "/files/report.pdf", "name": "report.pdf", "size": 40009, "browser": "Chrome", **k})


def test_the_link_grabber_shows_one_row_that_downloads_already(tab, web):
    tab.input.setPlainText("https://river.example/films")
    tab.take_btn.click()
    assert _pump(lambda: tab.browser_link.asked == [("https://river.example/films", "")])
    tab.quality.setCurrentIndex(1)
    tab.take(take.clean({"kind": "video", "page": "https://www.youtube.com/watch?v=BBBBBBBBBBB", "name": "Monsoon walk", "length": 222,
                         "browser": "Chrome", "referer": "https://river.example/films"}))
    assert _pump(lambda: tab.table.rowCount() == 1)
    it = next(iter(tab.m.items.values()))
    assert it.url.endswith("v=BBBBBBBBBBB") and it.media_format == tab.quality.currentData() and it.media_title == "Monsoon walk"
    assert tab.table.item(0, 0).text() == "Monsoon walk" and tab.table.item(0, 4).text() == "pointed"
    assert tab.now.following and tab.status.text() == "Taken from Chrome: the one video you pointed at"


def test_pointed_at_twice_is_one_download_and_other_links_keep_their_ticks(tab, web):
    from udp.grabber import GrabbedLink
    tab._show([GrabbedLink("https://a.example/1.zip", "1.zip", "Compressed", "http", "a"),
               GrabbedLink("https://a.example/2.zip", "2.zip", "Compressed", "http", "a", checked=False)], check=False)
    for _ in range(2):
        tab.take(_file(web))
        assert _pump(lambda: tab.table.rowCount() == 3 and tab.now.following)
        _pump(lambda: False, 0.3)
    assert len(tab.m.items) == 1 and [x.checked for x in tab.links] == [True, True, False]
    next(iter(tab.m.items.values())).status = "completed"
    assert _pump(lambda: not tab.now.following, 10)
    assert [x.checked for x in tab.links] == [False, True, False]            # (a second click won't fetch it again)


def test_find_files_offers_it_for_a_result_that_is_only_a_page_and_keeps_the_file_with_it(tab, web, settings):
    from udp import finder as fd
    from udp.gui.finder_page import FinderPage
    p = FinderPage(tab.m, settings)
    p.browsers = lambda: tab.browser_link
    p.resize(1130, 600)
    p.show()
    f = fd.Found(title="River survey", url="https://s.example/view/1", name="River survey.pdf", ext=".pdf", source="Web", page="https://s.example/p/1")
    good = fd.Found(title="Tables", url="https://s.example/t.pdf", name="t.pdf", ext=".pdf", source="Web")
    f.checked, good.checked = "web page", "ok"
    p.res = fd.SearchResult(files=[f, good], query="river")
    p._fill()
    p.table.selectRow(p.files.index(good))
    assert p.panel.take_b.isHidden()
    p.table.selectRow(p.files.index(f))
    assert not p.panel.take_b.isHidden() and "a page here" in p.panel.state_l.text()
    p.panel.take_b.click()
    assert _pump(lambda: tab.browser_link.asked)
    url, token = tab.browser_link.asked[0]
    assert url == "https://s.example/p/1" and token
    assert not p.take(_file(web, token="other"), tab)                       # somebody else's file is not this result's
    assert p.take(_file(web, token=token), tab)
    assert _pump(lambda: p.state_of(f)[0] == "queued")
    assert p.state_of(f)[1].url == web + "/files/report.pdf" and p.state_of(good)[0] == ""
    p.close()


def test_an_old_extension_is_named_not_waited_for():
    from udp.browser_link import BrowserLinks
    b = BrowserLinks()
    assert "No browser" in b.pick("https://a.example")
    b._links = [{"conn": None, "lock": threading.Lock(), "browser": "Chrome"}]
    b.ask = lambda *a, **k: [{"id": 1, "error": "no answer"}]
    assert "1.8" in b.pick("https://a.example")


def test_the_firefox_copy_has_it_too():
    a, b = ROOT / "browser_extension", ROOT / "browser_extension_firefox"
    assert (a / "pick.js").read_bytes() == (b / "pick.js").read_bytes()
    assert json.loads((a / "manifest.json").read_text())["version"] == json.loads((b / "manifest.json").read_text())["version"] == "1.8.0"


def test_a_protected_video_is_said_before_the_click_and_never_sent(point, web):
    p = point(web + "/twins")
    p.page.keyboard.press("Escape")
    p.page.evaluate("""async () => { const a = await navigator.requestMediaKeySystemAccess('org.w3.clearkey',
        [{initDataTypes: ['webm'], videoCapabilities: [{contentType: 'video/webm; codecs="vp8"'}]}]);
        const v = document.getElementById('a'); v.src = '/media/one.mp4'; await v.setMediaKeys(await a.createMediaKeys()); }""")
    p.start()
    x, y = p.at("#a")
    p.page.mouse.click(x, y)
    p.page.wait_for_timeout(800)
    assert p.c.got == []
    why = p.c.sw.evaluate("""async () => { const [t] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
        const [r] = await chrome.scripting.executeScript({target: {tabId: t.id}, func: () => window.__rangvoPick.now.why}); return r.result; }""")
    assert why == "Protected video"


def test_the_whole_way_from_the_mouse_to_the_file_on_the_disk(point, web, settings, tmp_path):
    """The click in the browser, the main window's own code, the Link Grabber, the download: byte for byte that file."""
    from PySide6.QtWidgets import QApplication
    from udp.db import Database
    from udp.gui.grabber_tab import GrabberTab
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    QApplication.instance() or QApplication([])
    p = point(web + "/cards")
    req = p.click("#dl")[0]
    m = DownloadManager(settings, Database(tmp_path / "w.db"))
    g, did = GrabberTab(m, settings), []
    g.resize(1130, 600)
    g.show()
    win = type("W", (), {"grabber": g, "page_widgets": {}, "bring_to_front": lambda s: did.append("front"),
                         "show_page": lambda s, k: did.append(k), "tray_message": lambda s, t, x, target="": did.append((t, target))})()
    try:
        MainWindow.handle_take_request(win, req)
        assert _pump(lambda: m.items and next(iter(m.items.values())).status in ("completed", "failed"), 20)
        it = next(iter(m.items.values()))
        assert it.status == "completed", it.error
        assert it.filename == "tables.xlsx" and Path(it.path).read_bytes() == b"z" * 5000 and len(m.items) == 1
        assert did == [("Downloading", "grabber")]                          # asked for in the browser: he stays there
        MainWindow.handle_take_request(win, {**req, "from_app": True})
        assert did[1:] == ["front", "grabber"]
    finally:
        g.close()
        m.shutdown()
