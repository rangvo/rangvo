import json

import httpx
import pytest

from udp.server import LocalServer, send_to_running

EXT = "chrome-extension://abcdefghijklmnop"


@pytest.fixture()
def api():
    got = {"add": [], "grab": [], "show": 0}
    srv = LocalServer(0, on_add=got["add"].append, on_grab=got["grab"].append,
                      on_show=lambda: got.__setitem__("show", got["show"] + 1))
    assert srv.start()
    yield srv, got
    srv.stop()


def client():
    return httpx.Client(trust_env=False, timeout=5)


def test_extension_can_add_and_grab(api):
    srv, got = api
    base = f"http://127.0.0.1:{srv.port}"
    with client() as c:
        r = c.get(f"{base}/ping", headers={"Origin": EXT})
        assert r.json()["app"] == "UniversalDownloaderPro"
        assert r.headers["access-control-allow-origin"] == EXT
        pre = c.options(f"{base}/add", headers={"Origin": EXT, "Access-Control-Request-Method": "POST"})
        assert pre.status_code == 204
        r = c.post(f"{base}/add", headers={"Origin": EXT}, json={
            "url": "https://x.test/a.zip", "referer": "https://x.test/", "cookies": "s=1", "ask": False,
            "text": "also https://x.test/b.pdf and junk javascript:alert(1)"})
        assert r.status_code == 200 and r.json()["count"] == 2
        r = c.post(f"{base}/grab", headers={"Origin": EXT}, json={
            "url": "https://x.test/page", "cookies": "s=1",
            "links": ["https://x.test/a.epub", "magnet:?xt=urn:btih:abc", "javascript:void(0)"]})
        assert r.status_code == 200
        r = c.post(f"{base}/add", headers={"Origin": EXT}, json={"url": "magnet:?xt=urn:btih:abc&dn=x"})
        assert r.status_code == 200
    req = got["add"][0]
    assert req["urls"] == ["https://x.test/a.zip", "https://x.test/b.pdf"]
    assert req["cookies"] == "s=1" and req["ask"] is False
    assert got["grab"] == [{"url": "https://x.test/page", "cookies": "s=1",
                            "links": ["https://x.test/a.epub", "magnet:?xt=urn:btih:abc"], "images": False}]
    assert got["add"][1]["urls"] == ["magnet:?xt=urn:btih:abc&dn=x"]


def test_websites_are_refused(api):
    srv, got = api
    base = f"http://127.0.0.1:{srv.port}"
    with client() as c:
        # a normal web page (has an Origin that is not an extension)
        r = c.post(f"{base}/add", headers={"Origin": "https://evil.example"}, json={"url": "https://e/x.exe"})
        assert r.status_code == 403
        # simple form-style request without our header
        r = c.post(f"{base}/add", content=b'{"url":"https://e/x.exe"}',
                   headers={"Content-Type": "text/plain"})
        assert r.status_code == 403
        # pre-flight from a web page
        r = c.options(f"{base}/add", headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        # DNS rebinding (Host header of an attacker domain)
        r = c.post(f"{base}/add", headers={"Host": "evil.example", "X-UDP": "1"}, json={"url": "https://e/x"})
        assert r.status_code == 403
        # bad links are dropped
        r = c.post(f"{base}/add", headers={"Origin": EXT}, json={"url": "file:///C:/Windows/win.ini"})
        assert r.status_code == 400
    assert got["add"] == []


def test_single_instance_handoff(api):
    srv, got = api
    assert send_to_running(srv.port, {"urls": ["https://x.test/f.iso"], "ask": True})
    assert got["add"][0]["urls"] == ["https://x.test/f.iso"]
    assert send_to_running(srv.port, {"show": True})
    assert got["show"] == 1
    assert not send_to_running(1, {"show": True}, timeout=0.3)    # nothing running there


def test_port_busy_returns_false(api):
    srv, _ = api
    other = LocalServer(srv.port)
    assert other.start() is False
