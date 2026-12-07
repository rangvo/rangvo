"""Remote control from a phone/tablet on the same Wi-Fi (like "My JDownloader", without any cloud
account): see progress, add links, pause/resume/remove.

Security:
- off by default; the user switches it on in Settings → Remote;
- a 6-digit PIN is required (QR code in Settings logs the phone in); 5 wrong PINs -> 60 s lock;
- Phase 92: or no PIN at all – "Ask the PC": the phone shows a 6-digit code, the PC asks "Allow this phone?" with
  the same code, and only a yes on the PC lets it in (the request is a secret only that phone holds, answered only
  to the same address; 2 minutes to answer; at most 3 waiting, 5 asks a minute from one address);
- session cookie is HttpOnly + SameSite=Strict (other websites can't use it);
- the Host header must be an IP address / localhost / this PC's name (blocks DNS rebinding);
- HTTP only on your home network – don't enable it on public Wi-Fi. For access from outside
  your home, use a free private-network tool such as Tailscale instead of opening router ports.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import hashlib
import hmac
import secrets
import socket
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import APP_NAME
from .utils import extract_urls, filename_from_url, human_size, human_speed

log = logging.getLogger(__name__)

MAX_FAILS = 5
LOCK_SECONDS = 60
MAX_FAILS_ALL = 20          # wrong PINs from all addresses together per minute (Phase 26: one device can't get round
#                             the per-address lock by changing its address)
SESSION_HOURS = 24 * 30
PAIR_WINDOW = 600           # 2.42.3: a QR code's one-time code changes every 10 minutes (the last one still works)
ASK_SECONDS = 120           # Phase 92: how long a phone's "Ask the PC" waits for the answer
ASK_MAX_WAITING = 3
ASK_PER_MINUTE = 5


PREFERRED_IP = ""               # Phase 95: the Wi-Fi / Ethernet adapter's address found by lan_check (not a VPN's)


def lan_ip() -> str:
    if PREFERRED_IP:
        return PREFERRED_IP
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))        # no packet is sent; picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def pair_code(pin: str, at: float | None = None) -> str:
    """2.42.3: the code in the QR picture – made from the PIN and the 10-minute window, so the picture never holds
    the PIN itself (a phone's QR scanner checks every link it reads with its maker's servers). The PC accepts it
    once, for up to 20 minutes; a new PIN makes new codes."""
    window = int((time.time() if at is None else at) // PAIR_WINDOW)
    mac = hmac.new((pin or "").encode(), f"rangvo-pair-{window}".encode(), hashlib.sha256).hexdigest()
    return mac[:16]


def pair_url(url: str, pin: str) -> str:
    return f"{url}?pair={pair_code(pin)}"


def new_pin() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def qr_png(text: str) -> bytes:
    import io
    import qrcode
    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%(app)s</title><style>
:root{--bg:#15171c;--p:#1c1f26;--p2:#232733;--b:#2e3342;--t:#e6e8ee;--m:#8b93a7;--a:#4f8cff;--ok:#34c38f;--e:#f46a6a;--w:#f1b44c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--t);font:15px system-ui,-apple-system,Segoe UI,sans-serif}
header{padding:14px 16px;background:var(--p);border-bottom:1px solid var(--b);display:flex;justify-content:space-between;align-items:center}
h1{font-size:17px;margin:0}.muted{color:var(--m);font-size:13px}main{padding:12px 16px;max-width:760px;margin:auto}
textarea,input{width:100%%;background:var(--p2);color:var(--t);border:1px solid var(--b);border-radius:8px;padding:10px;font:inherit}
button{background:var(--p2);color:var(--t);border:1px solid var(--b);border-radius:8px;padding:9px 14px;font:inherit}
button.pri{background:var(--a);border:none;color:#fff;font-weight:600}.row{display:flex;gap:8px;margin:8px 0}
.item{background:var(--p);border:1px solid var(--b);border-radius:10px;padding:10px 12px;margin:8px 0}
.name{font-weight:600;word-break:break-all}.bar{height:8px;background:var(--p2);border-radius:5px;overflow:hidden;margin:8px 0}
.bar>div{height:100%%;background:var(--a)}.st-completed .bar>div{background:var(--ok)}.st-failed .bar>div{background:var(--e)}
.st-paused .bar>div{background:var(--w)}.acts button{padding:5px 10px;font-size:13px}.err{color:var(--e);font-size:13px}
.tabs{display:flex;gap:6px;margin:4px 0 10px}.tabs button{flex:1}.tabs button.on{background:var(--a);color:#fff;border:none}
.pc{display:flex;justify-content:center;gap:8px;margin:12px 0}.pc button{font-size:20px;min-width:56px;padding:12px}
input[type=range]{width:100%%;accent-color:var(--a);padding:0;border:none;background:none}
.pl div{padding:8px 10px;border-bottom:1px solid var(--b)}.pl div.cur{color:var(--a);font-weight:600}
</style></head><body><header><h1>%(app)s</h1><span id="speed" class="muted"></span></header><main>
<div id="login" hidden><div id="askbox"><p>Connect this phone to the PC:</p>
<div class="row"><button class="pri" style="flex:1" onclick="ask()">Ask the PC to allow this phone</button></div>
<div id="asking" hidden><p>On the PC, check that it shows this code, then press <b>Allow</b>:</p>
<p id="acode" style="font-size:34px;letter-spacing:6px;text-align:center;font-weight:700;margin:8px 0"></p>
<p id="astat" class="muted" style="text-align:center">Waiting for the PC…</p></div></div>
<p class="muted" style="margin-top:18px">Or enter the PIN shown in the app (Settings → Remote):</p>
<div class="row"><input id="pin" inputmode="numeric" maxlength="6" placeholder="PIN"><button onclick="login()">Open</button></div>
<p id="lerr" class="err"></p></div>
<div id="app" hidden><div class="tabs"><button id="t_dl" class="on" onclick="tab('dl')">Downloads</button>
<button id="t_pl" onclick="tab('pl')">Player</button></div>
<div id="player" hidden><div class="item"><div id="ptitle" class="name">Nothing playing</div>
<input id="pseek" type="range" min="0" max="0" value="0" onchange="pact('seek',+this.value)">
<div class="muted"><span id="ptime">0:00 / 0:00</span></div>
<div class="pc"><button onclick="pact('prev')">⏮</button><button onclick="pact('back')">⏪</button>
<button id="pplay" class="pri" onclick="pact('toggle')">▶</button><button onclick="pact('fwd')">⏩</button>
<button onclick="pact('next')">⏭</button></div>
<div class="row"><button onclick="pact('mute')">🔇</button><input id="pvol" type="range" min="0" max="150" onchange="pact('volume',+this.value)">
<button onclick="pact('fullscreen')">⛶</button></div></div><div id="plist" class="pl"></div></div>
<div id="downloads"><textarea id="links" rows="3" placeholder="Paste links (videos, files, magnet links…)"></textarea>
<div class="row"><button class="pri" onclick="add()">Download</button><button onclick="all('resume')">Resume all</button>
<button onclick="all('pause')">Pause all</button></div><div id="list"></div></div></div>
<script>
async function api(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:{'Content-Type':'application/json','X-UDP-Remote':'1'},body:b?JSON.stringify(b):undefined});if(r.status==401){show(false);throw 0}return r.json()}
function show(ok){document.getElementById('login').hidden=ok;document.getElementById('app').hidden=!ok}
async function login(){const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json','X-UDP-Remote':'1'},body:JSON.stringify({pin:pin.value})});const j=await r.json();if(j.ok){show(true);refresh()}else lerr.textContent=j.error}
let askid='';function devname(){const u=navigator.userAgent;return /iPhone/.test(u)?'iPhone':/iPad/.test(u)?'iPad':/Android/.test(u)?(/Mobile/.test(u)?'Android phone':'Android tablet'):'Browser'}
async function ask(){lerr.textContent='';const r=await fetch('/api/pair',{method:'POST',headers:{'Content-Type':'application/json','X-UDP-Remote':'1'},body:JSON.stringify({name:devname()})});const j=await r.json();
if(!j.ok){lerr.textContent=j.error;return}askid=j.id;acode.textContent=j.code.slice(0,3)+' '+j.code.slice(3);asking.hidden=false;astat.textContent='Waiting for the PC…';setTimeout(askpoll,1000)}
async function askpoll(){if(!askid)return;const r=await fetch('/api/pair-status',{method:'POST',headers:{'Content-Type':'application/json','X-UDP-Remote':'1'},body:JSON.stringify({id:askid})});const j=await r.json();
if(j.state=='approved'){askid='';asking.hidden=true;show(true);refresh();return}
if(j.state=='pending'){setTimeout(askpoll,1000);return}askid='';astat.textContent=j.state=='denied'?'The PC said no.':'No answer from the PC – ask again.'}
async function add(){const t=links.value.trim();if(!t)return;const j=await api('/api/add',{text:t});links.value='';refresh()}
async function all(a){await api('/api/all',{action:a});refresh()}
async function act(id,a){if(a=='remove'&&!confirm('Remove from the list?'))return;await api('/api/action',{id,action:a});refresh()}
function esc(s){return s.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function refresh(){try{const j=await api('/api/items');show(true);speed.textContent=j.speed+' · '+j.active+' active';
list.innerHTML=j.items.map(i=>`<div class="item st-${i.status}"><div class="name">${esc(i.name)}</div>
<div class="bar"><div style="width:${i.progress}%%"></div></div><div class="muted">${esc(i.detail)}</div>
${i.error?`<div class="err">${esc(i.error)}</div>`:''}<div class="row acts">
${['downloading','queued'].includes(i.status)?`<button onclick="act('${i.id}','pause')">Pause</button>`:''}
${['paused','failed'].includes(i.status)?`<button onclick="act('${i.id}','start')">Resume</button>`:''}
<button onclick="act('${i.id}','remove')">Remove</button></div></div>`).join('')||'<p class="muted">No downloads yet.</p>'}catch(e){}}
let cur='dl';function tab(t){cur=t;downloads.hidden=t!='dl';player.hidden=t!='pl';
t_dl.className=t=='dl'?'on':'';t_pl.className=t=='pl'?'on':'';t=='pl'?prefresh():refresh()}
function tm(s){s=Math.floor(s||0);const h=Math.floor(s/3600),m=Math.floor(s%%3600/60),x=('0'+s%%60).slice(-2);return h?h+':'+('0'+m).slice(-2)+':'+x:m+':'+x}
let plid=0;async function pact(a,v){await api('/api/player',{action:a,value:v,check:plid});setTimeout(prefresh,300)}
async function prefresh(){try{const j=await api('/api/player');if(!j.available){ptitle.textContent='Open the Player page in the app first.';return}
ptitle.textContent=j.title||'Nothing playing';ptime.textContent=tm(j.pos)+' / '+tm(j.dur)+(j.casting?' · on TV':'');
if(document.activeElement!==pseek){pseek.max=Math.floor(j.dur);pseek.value=Math.floor(j.pos)}
if(j.max_volume)pvol.max=j.max_volume;if(document.activeElement!==pvol)pvol.value=j.volume;pplay.textContent=j.paused?'▶':'⏸';plid=j.playlist_id||0;
plist.innerHTML=j.playlist.map((n,i)=>`<div class="${i==j.index?'cur':''}" onclick="pact('play_index',${i})">${esc(n)}</div>`).join('')}catch(e){}}
refresh();setInterval(()=>cur=='dl'?refresh():prefresh(),1500);
</script></main></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    server_version = "UDP-Remote"
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        log.debug("remote: " + fmt, *args)

    @property
    def rs(self) -> "RemoteServer":
        return self.server.rs  # type: ignore[attr-defined]

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host in ("localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local"):
            return True
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def _session_ok(self) -> bool:
        c = SimpleCookie(self.headers.get("Cookie") or "")
        tok = c.get("udp_session")
        return bool(tok) and self.rs.valid_session(tok.value)

    def _send(self, code, body, ctype="application/json", cookie: str | None = None):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        if u.path == "/":
            q = parse_qs(u.query)
            pin, code = q.get("pin", [""])[0], q.get("pair", [""])[0]
            if pin or code:                            # QR code login (2.42.3: a one-time code, not the PIN)
                ok, _ = (self.rs.check_pair(code, self.client_address[0]) if code else
                         self.rs.check_pin(pin, self.client_address[0]))
                if ok:
                    tok = self.rs.new_session()
                    self.send_response(303)
                    self.send_header("Location", "/")
                    self.send_header("Set-Cookie", self.rs.cookie(tok))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            return self._send(200, PAGE % {"app": APP_NAME}, "text/html")
        if u.path == "/api/items":
            if not self._session_ok():
                return self._send(401, {"error": "login"})
            return self._send(200, self.rs.snapshot())
        if u.path == "/api/player":
            if not self._session_ok():
                return self._send(401, {"error": "login"})
            return self._send(200, self.rs.player_state())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-UDP-Remote") != "1":
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 200_000)) or b"{}") if n else {}
        except Exception:  # noqa: BLE001
            return self._send(400, {"error": "bad json"})
        path = urlparse(self.path).path
        if path == "/api/pair":                            # Phase 92: "Ask the PC"
            ok, res = self.rs.request_pair(self.client_address[0], str(body.get("name", "")))
            return self._send(200, {"ok": True, **res} if ok else {"ok": False, "error": res})
        if path == "/api/pair-status":
            state, tok = self.rs.pair_status(str(body.get("id", "")), self.client_address[0])
            return self._send(200, {"state": state}, cookie=self.rs.cookie(tok) if tok else None)
        if path == "/api/login":
            ok, err = self.rs.check_pin(str(body.get("pin", "")), self.client_address[0])
            if not ok:
                return self._send(200, {"ok": False, "error": err})
            return self._send(200, {"ok": True}, cookie=self.rs.cookie(self.rs.new_session()))
        if not self._session_ok():
            return self._send(401, {"error": "login"})
        m = self.rs.manager
        if path == "/api/add":
            urls = extract_urls(str(body.get("text", "")))[:200]
            for url in urls:
                self.rs.on_add(url)
            return self._send(200, {"ok": True, "count": len(urls)})
        if path == "/api/action":
            iid, action = str(body.get("id", "")), body.get("action")
            if action == "pause":
                m.pause(iid)
            elif action == "start":
                m.start(iid)
            elif action == "remove":
                m.remove(iid)
            return self._send(200, {"ok": True})
        if path == "/api/all":
            (m.pause_all if body.get("action") == "pause" else m.resume_all)()
            return self._send(200, {"ok": True})
        if path == "/api/player":
            action = str(body.get("action", ""))
            if action not in PLAYER_ACTIONS:
                return self._send(400, {"error": "unknown action"})
            value = body.get("value")
            if value is not None and not isinstance(value, (int, float)):
                return self._send(400, {"error": "bad value"})
            check = body.get("check")
            ok = self.rs.player_action(action, value, check if isinstance(check, int) else None)
            return self._send(200 if ok else 409, {"ok": ok})
        self._send(404, {"error": "not found"})


PLAYER_ACTIONS = {"toggle", "next", "prev", "back", "fwd", "stop", "mute", "fullscreen", "snapshot", "seek",
                  "volume", "play_index"}


class RemoteServer:
    def __init__(self, manager, settings, on_add=None, player=None):
        self.manager = manager
        self.player = player or (lambda: None)      # returns the PlayerPage (or None when not opened yet)
        self.settings = settings
        # (links from the phone never borrow the browser's logins – manager._browser_login, Phase 26)
        self.on_add = on_add or (lambda url: manager.add(url, source="remote"))
        self.httpd: ThreadingHTTPServer | None = None
        self._sessions: dict[str, float] = {}
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._asks: dict[str, dict] = {}                 # Phase 92: phones waiting for "Allow" on the PC
        self._ask_times: dict[str, list[float]] = {}
        self.on_pair = None                              # (set by the window: called with the request – any thread)
        pin = settings.remote_pin or ""
        if not (pin.isdigit() and len(pin) >= 6):           # (a weak PIN from an edited settings.json – Phase 26)
            settings.remote_pin = new_pin()

    # ---------------------------------------------------------------- auth
    def check_pin(self, pin: str, ip: str) -> tuple[bool, str]:
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._fails.items() if not v or now - v[-1] >= LOCK_SECONDS]:
                self._fails.pop(k, None)                  # (forget old addresses – memory stays small)
            fails = [t for t in self._fails.get(ip, []) if now - t < LOCK_SECONDS]
            self._fails[ip] = fails
            if len(fails) >= MAX_FAILS:
                return False, f"Too many wrong PINs – wait {int(LOCK_SECONDS - (now - fails[0]))} s"
            everyone = sorted(t for v in self._fails.values() for t in v if now - t < LOCK_SECONDS)
            if len(everyone) >= MAX_FAILS_ALL:
                return False, f"Too many wrong PINs – wait {int(LOCK_SECONDS - (now - everyone[0]))} s"
            if secrets.compare_digest(pin.strip().encode(), (self.settings.remote_pin or "").encode()):
                self._fails.pop(ip, None)
                return True, ""
            fails.append(now)
            return False, "Wrong PIN"

    def check_pair(self, code: str, ip: str) -> tuple[bool, str]:
        """A QR code's one-time code: this 10-minute window's or the last one's, each only once. Wrong codes count
        as wrong PINs (the same lock-out)."""
        now = time.time()
        pin = self.settings.remote_pin or ""
        with self._lock:
            fails = [t for t in self._fails.get(ip, []) if now - t < LOCK_SECONDS]
            if len(fails) >= MAX_FAILS:
                return False, f"Too many wrong PINs – wait {int(LOCK_SECONDS - (now - fails[0]))} s"
            used = getattr(self, "_used_pairs", set())
            self._used_pairs = {c for c in used if c[1] >= int(now // PAIR_WINDOW) - 1}
            for at in (now, now - PAIR_WINDOW):
                good = pair_code(pin, at)
                key = (good, int(at // PAIR_WINDOW))
                if code and secrets.compare_digest(code.strip().encode(), good.encode()) and key not in used:
                    self._used_pairs.add(key)
                    self._fails.pop(ip, None)
                    return True, ""
            fails.append(now)
            self._fails[ip] = fails
            return False, "This QR code was used already or is too old – scan the one on the PC again"

    # ---------------------------------------------------------------- Phase 92: "Ask the PC"
    def _drop_old_asks(self, now: float) -> None:
        for k in [k for k, a in self._asks.items() if now - a["t"] > ASK_SECONDS + 60]:
            self._asks.pop(k, None)
        for k in [k for k, v in self._ask_times.items() if not v or now - v[-1] > 60]:
            self._ask_times.pop(k, None)

    def request_pair(self, ip: str, name: str) -> tuple[bool, dict | str]:
        """A phone asks to be let in: (True, {"id", "code"}) – the PC is asked (on_pair) – or (False, why)."""
        now = time.time()
        name = "".join(c for c in (name or "")[:40] if c.isprintable()).strip() or "A phone"
        with self._lock:
            self._drop_old_asks(now)
            times = [t for t in self._ask_times.get(ip, []) if now - t < 60]
            if len(times) >= ASK_PER_MINUTE:
                return False, "Too many requests – wait a minute"
            waiting = [a for a in self._asks.values() if a["state"] == "pending" and now - a["t"] < ASK_SECONDS]
            if any(a["ip"] == ip for a in waiting):
                for a in waiting:                        # (asked again from the same phone: the old one goes)
                    if a["ip"] == ip:
                        a["state"] = "expired"
                waiting = [a for a in waiting if a["ip"] != ip]
            if len(waiting) >= ASK_MAX_WAITING:
                return False, "Other devices are waiting for the PC's answer – try again in a minute"
            times.append(now)
            self._ask_times[ip] = times
            rid = secrets.token_urlsafe(24)
            code = f"{secrets.randbelow(1_000_000):06d}"
            req = {"id": rid, "code": code, "ip": ip, "name": name, "t": now, "state": "pending", "taken": False}
            self._asks[rid] = req
        cb = self.on_pair
        if cb is not None:
            try:
                cb(dict(req))
            except Exception:  # noqa: BLE001
                log.exception("remote: asking the PC failed")
        return True, {"id": rid, "code": code}

    def answer_pair(self, rid: str, allow: bool) -> bool:
        """The PC's answer (Allow / Don't allow). False when the request is gone or too old."""
        with self._lock:
            a = self._asks.get(rid)
            if not a or a["state"] != "pending" or time.time() - a["t"] > ASK_SECONDS:
                return False
            a["state"] = "approved" if allow else "denied"
            return True

    def pair_status(self, rid: str, ip: str) -> tuple[str, str]:
        """(state, session token) – the token once, only to the address that asked."""
        now = time.time()
        with self._lock:
            a = self._asks.get(rid) if rid else None
            if not a or a["ip"] != ip:
                return "expired", ""
            if a["state"] == "pending" and now - a["t"] > ASK_SECONDS:
                a["state"] = "expired"
            if a["state"] != "approved":
                return a["state"], ""
            if a["taken"]:
                return "expired", ""
            a["taken"] = True
        return "approved", self.new_session()

    def pending_pairs(self) -> list[dict]:
        now = time.time()
        with self._lock:
            return [dict(a) for a in self._asks.values() if a["state"] == "pending" and now - a["t"] <= ASK_SECONDS]

    def new_session(self) -> str:
        tok = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[tok] = time.time() + SESSION_HOURS * 3600
        return tok

    def valid_session(self, tok: str) -> bool:
        with self._lock:
            now = time.time()
            for k in [k for k, v in self._sessions.items() if v <= now]:
                self._sessions.pop(k, None)               # (expired sessions are dropped – Phase 26)
            exp = self._sessions.get(tok)
            return bool(exp and exp > now)

    def revoke_all(self) -> None:
        with self._lock:
            self._sessions.clear()

    @staticmethod
    def cookie(tok: str) -> str:
        return f"udp_session={tok}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_HOURS * 3600}"

    # ---------------------------------------------------------------- data
    def snapshot(self) -> dict:
        m = self.manager
        items = []
        for it in m.list_items()[-200:]:
            sp = m.speed_of(it.id)
            detail = it.note or (f"{human_size(it.downloaded)} / {human_size(it.size)}" if it.size else
                                 human_size(it.downloaded) if it.downloaded else it.status.capitalize())
            if sp:
                detail += f" · {human_speed(sp)}"
            name = it.filename or it.media_title or filename_from_url(it.page_url or it.url) or it.url
            items.append({"id": it.id, "name": name, "status": it.status,
                          "progress": round(it.progress, 1), "detail": detail, "error": it.error[:200]})
        items.reverse()
        return {"items": items, "speed": human_speed(m.total_speed()) or "0 B/s", "active": m.active_count()}

    def player_state(self) -> dict:
        p = self.player()
        if p is None:
            return {"available": False}
        st = p.remote_state()
        st["available"] = True
        return st

    def player_action(self, action: str, value=None, check: int | None = None) -> bool:
        p = self.player()
        if p is None:
            return False
        try:
            p.remote_action(action, value, check)
        except TypeError:                        # (older callers without the playlist check)
            p.remote_action(action, value)
        return True

    def url(self) -> str:
        return f"http://{lan_ip()}:{self.port}/"

    def login_url(self) -> str:
        """The address in the QR picture: a one-time code, not the PIN (2.42.3)."""
        return pair_url(self.url(), self.settings.remote_pin)

    def plain_url(self) -> str:
        """Phase 92: the address alone (the QR picture when "Ask the PC" is chosen: no code in it at all)."""
        return self.url()

    # ------------------------------------------------------------- control
    @property
    def port(self) -> int:
        return self.httpd.server_address[1] if self.httpd else self.settings.remote_port

    def start(self, host: str = "0.0.0.0") -> bool:
        try:
            self.httpd = ThreadingHTTPServer((host, self.settings.remote_port), _Handler)
        except OSError as e:
            log.warning("remote control could not start: %s", e)
            return False
        self.httpd.daemon_threads = True
        self.httpd.rs = self  # type: ignore[attr-defined]
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="udp-remote").start()
        return True

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
