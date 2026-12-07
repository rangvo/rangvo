"""Phase 11: remote control web page (phone on the same Wi-Fi)."""
import time

import httpx
import pytest

from udp.db import Database
from udp.manager import DownloadManager
from udp.remote import RemoteServer, qr_png


@pytest.fixture()
def remote(settings, tmp_path):
    settings.remote_port = 0
    m = DownloadManager(settings, Database(tmp_path / "r.db"), autostart_loop=False)
    m.stop_queue()
    rs = RemoteServer(m, settings, on_add=lambda u: m.add(u, start_now=False))
    assert rs.start("127.0.0.1")
    yield rs, m, f"http://127.0.0.1:{rs.port}"
    rs.stop()


def c():
    return httpx.Client(trust_env=False, timeout=5)


H = {"X-UDP-Remote": "1"}


def test_pin_login_add_and_control(remote):
    rs, m, base = remote
    assert len(rs.settings.remote_pin) == 6
    with c() as cl:
        assert "enter the PIN" in cl.get(base + "/").text            # (Phase 92: after "Ask the PC")
        assert cl.get(base + "/api/items").status_code == 401
        assert cl.post(base + "/api/login", json={"pin": "000000" if rs.settings.remote_pin != "000000" else "1"},
                       headers=H).json()["ok"] is False
        r = cl.post(base + "/api/login", json={"pin": rs.settings.remote_pin}, headers=H)
        assert r.json()["ok"] and "HttpOnly" in r.headers["set-cookie"] and "SameSite=Strict" in r.headers["set-cookie"]
        r = cl.post(base + "/api/add", json={"text": "get https://x.test/a.zip and magnet:?xt=urn:btih:abc"}, headers=H)
        assert r.json()["count"] == 2
        items = cl.get(base + "/api/items").json()["items"]
        assert {i["name"] for i in items} >= {"a.zip"}
        iid = items[0]["id"]
        cl.post(base + "/api/action", json={"id": iid, "action": "pause"}, headers=H)
        assert m.get(iid).status == "paused"
        cl.post(base + "/api/action", json={"id": iid, "action": "remove"}, headers=H)
        time.sleep(0.2)
        assert m.get(iid) is None


def test_qr_link_logs_in(remote):
    rs, m, base = remote
    with c() as cl:
        r = cl.get(base + f"/?pin={rs.settings.remote_pin}", follow_redirects=False)
        assert r.status_code == 303 and "udp_session" in r.headers["set-cookie"]
    assert qr_png(rs.login_url())[:4] == b"\x89PNG"


def test_brute_force_lockout_and_attacks_refused(remote):
    rs, m, base = remote
    with c() as cl:
        for _ in range(5):
            cl.post(base + "/api/login", json={"pin": "999999x"}, headers=H)
        r = cl.post(base + "/api/login", json={"pin": rs.settings.remote_pin}, headers=H)
        assert r.json()["ok"] is False and "Too many" in r.json()["error"]     # even the right PIN is locked
        # another website can't post (no custom header -> no pre-flight-free request)
        assert cl.post(base + "/api/add", json={"text": "https://e/x"}).status_code == 403
        # DNS rebinding (attacker hostname) is refused
        assert cl.get(base + "/", headers={"Host": "evil.example"}).status_code == 403


class FakePlayer:
    def __init__(self):
        self.calls = []

    def remote_state(self):
        return {"title": "Film.mkv", "pos": 12.5, "dur": 100.0, "paused": False, "volume": 80, "muted": False,
                "casting": False, "playlist": ["Film.mkv", "Song.mp3"], "index": 0}

    def remote_action(self, action, value=None):
        self.calls.append((action, value))


def test_player_remote(remote):
    rs, m, base = remote
    fp = FakePlayer()
    with c() as cl:
        cl.post(base + "/api/login", json={"pin": rs.settings.remote_pin}, headers=H)
        assert cl.get(base + "/api/player").json() == {"available": False}      # Player page not opened yet
        assert cl.post(base + "/api/player", json={"action": "toggle"}, headers=H).status_code == 409
        rs.player = lambda: fp
        st = cl.get(base + "/api/player").json()
        assert st["available"] and st["title"] == "Film.mkv" and st["playlist"][1] == "Song.mp3"
        for body in ({"action": "toggle"}, {"action": "seek", "value": 42}, {"action": "volume", "value": 120},
                     {"action": "play_index", "value": 1}):
            assert cl.post(base + "/api/player", json=body, headers=H).json()["ok"]
        assert cl.post(base + "/api/player", json={"action": "rm -rf"}, headers=H).status_code == 400
        assert cl.post(base + "/api/player", json={"action": "seek", "value": "x"}, headers=H).status_code == 400
        assert "Player" in cl.get(base + "/").text
    with c() as anon:
        assert anon.get(base + "/api/player").status_code == 401
        assert anon.post(base + "/api/player", json={"action": "toggle"}, headers=H).status_code == 401
    assert fp.calls == [("toggle", None), ("seek", 42), ("volume", 120), ("play_index", 1)]


def test_the_qr_code_holds_a_one_time_code_not_the_pin(remote):
    """2.42.3: a phone's QR scanner checks every link with its maker's servers – so the picture never holds the PIN.
    The code works once, for up to 20 minutes; a new PIN makes new codes."""
    from udp import remote as rm
    rs, m, base = remote
    pin = rs.settings.remote_pin
    url = rs.login_url()
    assert pin not in url and "?pair=" in url
    code = url.split("?pair=")[1]
    with c() as cl:
        r = cl.get(base + f"/?pair={code}", follow_redirects=False)
        assert r.status_code == 303 and "udp_session" in r.headers["set-cookie"]
    with c() as cl:                                           # (once only)
        r = cl.get(base + f"/?pair={code}", follow_redirects=False)
        assert r.status_code == 200 and "set-cookie" not in r.headers
    old = rm.pair_code(pin, time.time() - 2 * rm.PAIR_WINDOW)  # (too old)
    assert not rs.check_pair(old, "10.0.0.9")[0]
    last = rm.pair_code(pin, time.time() - rm.PAIR_WINDOW)     # (the last window's still works – once)
    assert rs.check_pair(last, "10.0.0.9")[0] and not rs.check_pair(last, "10.0.0.9")[0]
    assert rm.pair_code("123456") != rm.pair_code("654321")
