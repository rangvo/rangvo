"""Phase 39: Facebook / Instagram share-link downloads (facebook.com/share/v|r/<code>) now resolve to the
canonical /reel/ or /watch/ URL that yt-dlp can really download; clearer login error; name reverted to
Universal Downloader Pro (Omnara was already trademarked)."""
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

from udp import APP_NAME
from udp.config import Settings
from udp.engine import media_engine as me


# ------------------------------------------------------------------ detection
def test_share_links_route_to_media_but_have_no_dedicated_extractor():
    share = ["https://www.facebook.com/share/v/19n1PRMUwq/",
             "https://www.facebook.com/share/r/1CR9GGVs7u/",
             "https://www.facebook.com/share/r/1HRBS1vACQ/"]
    for u in share:
        assert me.is_share_link(u) and me.is_media_url(u)      # treated as a video to try
        assert not me._dedicated(u)                            # ...but yt-dlp can't take the /share/ URL itself
    # the canonical forms it resolves TO do have dedicated extractors
    assert me._dedicated("https://www.facebook.com/reel/123456789")
    assert me._dedicated("https://www.facebook.com/watch/?v=123456789")
    # a direct, already-downloadable URL is left untouched (no needless network hop)
    assert me.prepare_url("https://www.facebook.com/reel/123456789", Settings()) == \
        "https://www.facebook.com/reel/123456789"


# ------------------------------------------------------------------ canonical extraction (pure, offline)
def test_canonical_from_redirect_and_html():
    src_r = "https://www.facebook.com/share/r/CODE/"
    src_v = "https://www.facebook.com/share/v/CODE/"
    # a plain redirect to the real page
    assert me._canonical(src_r, "https://www.facebook.com/reel/111") == "https://www.facebook.com/reel/111"
    assert me._canonical(src_v, "https://www.facebook.com/watch/?v=222") == "https://www.facebook.com/watch/?v=222"
    # a login wall that carries the real URL in ?next=
    nxt = "https://www.facebook.com/login/?next=" + quote("https://www.facebook.com/reel/333", safe="")
    assert me._canonical(src_r, nxt) == "https://www.facebook.com/reel/333"
    # m.facebook.com/reel/<id> already has a dedicated extractor -> accepted as-is (yt-dlp handles it)
    got = me._canonical(src_r, "https://m.facebook.com/reel/444?x=1")
    assert "/reel/444" in got and me._dedicated(got)
    # the id only in the page HTML (consent/interstitial page)
    html_og = '<meta property="og:url" content="https://www.facebook.com/reel/555"/>'
    assert me._canonical(src_r, None, html_og) == "https://www.facebook.com/reel/555"
    html_json = '<html>...{"reelId":"6600000066","foo":1}...</html>'
    assert me._canonical(src_r, None, html_json) == "https://www.facebook.com/reel/6600000066"
    html_fburl = '<meta property="al:android:url" content="fb://reel/?id=777"/>'
    assert me._canonical(src_v, None, html_fburl) == "https://www.facebook.com/reel/777"
    assert me._canonical(src_r, "https://www.facebook.com/share/r/OTHER/") is None   # not resolvable


# ------------------------------------------------------------------ end to end through a mock "Facebook"
class _FB(BaseHTTPRequestHandler):
    routes: dict = {}
    def log_message(self, *a): pass
    def do_GET(self):
        kind, payload = self.routes.get(self.path, ("404", ""))
        if kind == "redirect":
            self.send_response(302); self.send_header("Location", payload); self.send_header("Content-Length","0")
            self.end_headers(); return
        body = payload.encode()
        self.send_response(200 if kind == "html" else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


@pytest.fixture(scope="module")
def fb():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FB)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    _FB.routes = {
        "/share/v/CODE/": ("redirect", "https://www.facebook.com/watch/?v=789"),
        "/share/r/CODE/": ("redirect", "https://www.facebook.com/reel/123456"),
        "/share/r/LOGIN/": ("redirect",
            "https://www.facebook.com/login/?next=" + quote("https://www.facebook.com/reel/246", safe="")),
        "/share/r/HTML/": ("html", '<html><head><meta property="og:url" '
                                    'content="https://www.facebook.com/reel/999"></head></html>'),
        "/share/r/DEAD/": ("html", "<html>nothing useful here</html>"),
    }
    yield base
    httpd.shutdown()


@pytest.mark.parametrize("path,expect", [
    ("/share/v/CODE/", "https://www.facebook.com/watch/?v=789"),
    ("/share/r/CODE/", "https://www.facebook.com/reel/123456"),
    ("/share/r/LOGIN/", "https://www.facebook.com/reel/246"),
    ("/share/r/HTML/", "https://www.facebook.com/reel/999"),
    ("/share/r/DEAD/", None),
])
def test_follow_to_media_resolves_fb_share_links(fb, path, expect):
    assert me.follow_to_media(fb + path, Settings(user_agent="UA", timeout=10)) == expect


def test_resolver_cookies_safe_with_no_cookies():
    assert me._resolver_cookies("https://www.facebook.com/share/r/x/", Settings(), None) is None


# ------------------------------------------------------------------ clearer error
def test_facebook_login_error_is_actionable():
    class YErr(Exception): pass
    msg = me._clean_error(YErr("ERROR: [facebook] 123: Cannot parse data"),
                          "https://www.facebook.com/share/r/CODE/")
    assert "Use cookies from browser" in msg and "Facebook" in msg
    # unsupported-url on facebook also points at cookies/extension
    msg2 = me._clean_error(YErr("Unsupported URL: https://www.facebook.com/share/v/x/"),
                           "https://www.facebook.com/share/v/x/")
    assert "cookies" in msg2.lower()
    # a non-facebook generic error is left mostly as-is
    msg3 = me._clean_error(YErr("HTTP Error 404: Not Found"), "https://example.com/x")
    assert "404" in msg3


# ------------------------------------------------------------------ name reverted (Phase 39); the owner chose Rangvo in Phase 77
def test_name_is_universal_downloader_pro():
    assert APP_NAME == "Rangvo"                       # (Phase 77 – "Omnara" stays gone; test_phase77 checks the rest)
