"""The app's doors for the browser extension, a second start of the app and (optionally) other programs.

* The private channel (udp/ipc.py – a named pipe with a secret key) is always on: the browser extension reaches
  it through the native-messaging host (udp/native_host.py), and a second start of the app hands its links over
  through it.
* The HTTP port on 127.0.0.1 (default 47123) is **off by default** since Phase 23. It opens for either of two
  switches in Settings → Browser:
  - "local HTTP port" – the old extension routes (/ping, /add, /grab, /show) for older extension versions;
  - "automation API" (Phase 24) – /api/v1/… for the user's own scripts, every request with the personal token
    (`Authorization: Bearer <token>`), never from a web page or an extension (any Origin header is refused).
    Documented in API.md. The command line (udp/cli.py) uses the private channel instead and needs no token.
* Commands that read or change the download list (list, status, pause, resume, remove, queue) and the "folder"
  of an add are only accepted from trusted doors – the automation API and the command line ("_trusted"); the
  extension's doors strip that flag.

Security of the extension routes on the HTTP port (they are reachable by any web page the user visits):

- binds to 127.0.0.1 only;
- Host header must be 127.0.0.1/localhost (blocks DNS-rebinding);
- a request is accepted only if it comes from a browser extension (Origin chrome-extension://,
  moz-extension://, extension://) OR from a local program that sends the custom header
  `X-UDP: 1` without any Origin. Web pages always send an Origin and cannot add custom
  headers without a CORS pre-flight, which is refused;
- only JSON bodies up to 1 MB and only http/https/ftp links are accepted.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import socket
import sys
import threading
from urllib.parse import parse_qs, unquote, urlsplit
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import APP_ID, __version__

log = logging.getLogger(__name__)

EXT_ORIGINS = ("chrome-extension://", "moz-extension://", "extension://", "safari-web-extension://")
MAX_BODY = 1_000_000
MAX_URLS = 500


def _valid_url(u) -> bool:
    return (isinstance(u, str) and len(u) < 8000
            and u.lower().startswith(("http://", "https://", "ftp://", "magnet:?")))


class _OwnPortServer(ThreadingHTTPServer):
    """Phase 109.4: the HTTP port is ours alone. Python's HTTP server asks for SO_REUSEADDR; on Windows that lets a
    second program open a port that is already in use (Linux refuses) – both then answered on it, and "port busy"
    was never noticed (tests/test_server.py failed on the owner's PC). Windows gets SO_EXCLUSIVEADDRUSE instead."""
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    server_version = "UDP"
    # one request per connection: tiny local API, and stop() then really stops answering
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):  # route to our log
        log.debug("api: " + fmt, *args)

    # ------------------------------------------------------------ helpers
    def _origin_ok(self) -> tuple[bool, str | None]:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost"):
            return False, None
        origin = self.headers.get("Origin")
        if origin:
            return origin.startswith(EXT_ORIGINS), origin
        return self.headers.get("X-UDP") == "1", None

    def _drain(self) -> None:
        """Phase 109.4: read what is left of a refused request's body first. On Windows a connection closed with
        unread bytes is reset – the caller got "connection aborted" (WinError 10053) instead of the answer
        (tests/test_server.py, now and then). At most MAX_BODY, waiting at most 2 s."""
        if getattr(self, "_body_read", False) or self.command not in ("POST", "PUT", "DELETE", "PATCH"):
            return
        self._body_read = True
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if 0 < n <= MAX_BODY:
            try:
                self.connection.settimeout(2)
                self.rfile.read(n)
            except OSError:
                pass

    def _send(self, code: int, body: dict, origin: str | None = None):
        data = json.dumps(body).encode()
        if code >= 400:
            self._drain()
        self.send_response(code)
        if code >= 400:
            # the request body may be unread: never reuse this connection
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------- verbs
    def do_OPTIONS(self):
        ok, origin = self._origin_ok()
        if not ok or not origin:
            self._send(403, {"error": "forbidden"})
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-UDP")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------ automation API (/api/v1, Phase 24)
    def _api(self, method: str) -> None:
        api: LocalServer = self.server.api  # type: ignore[attr-defined]
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if not api.api_token() or host not in ("127.0.0.1", "localhost"):
            self._send(404, {"error": "the automation API is switched off"})
            return
        if self.headers.get("Origin"):                       # web pages and extensions: never
            self._send(403, {"error": "forbidden"})
            return
        auth = self.headers.get("Authorization") or ""
        if not (auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip().encode(), api.api_token().encode())):
            self._send(401, {"error": "missing or wrong token"})
            return
        body = {}
        if method in ("POST", "DELETE"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(400, {"error": "bad body"})
                return
            if length:
                try:
                    self._body_read = True
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    self._send(400, {"error": "invalid json"})
                    return
        u = urlsplit(self.path)
        parts = [unquote(p) for p in u.path.split("/")[3:] if p]          # after /api/v1
        query = {k: v[-1] for k, v in parse_qs(u.query).items()}
        msg = api_route(method, parts, body, query)
        if msg is None:
            self._send(404, {"error": "not found"})
            return
        reply = api.handle({**msg, "_trusted": True})
        self._send(reply.pop("status", 200), reply)

    def do_DELETE(self):
        if self.path.startswith("/api/v1/"):
            self._api("DELETE")
        else:
            self._send(404, {"error": "not found"})

    def do_GET(self):
        if self.path.startswith("/api/v1/") or self.path == "/api/v1":
            self._api("GET")
            return
        if not self.server.api.legacy:  # type: ignore[attr-defined]
            self._send(404, {"error": "not found"})
            return
        ok, origin = self._origin_ok()
        if self.path.rstrip("/") == "/ping":
            if not ok:
                self._send(403, {"error": "forbidden"})
                return
            self._send(200, {"app": APP_ID, "version": __version__}, origin)
            return
        self._send(404, {"error": "not found"}, origin if ok else None)

    def do_POST(self):
        if self.path.startswith("/api/v1/"):
            self._api("POST")
            return
        if not self.server.api.legacy:  # type: ignore[attr-defined]
            self._send(404, {"error": "not found"})
            return
        ok, origin = self._origin_ok()
        if not ok:
            self._send(403, {"error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self._send(400, {"error": "bad body"}, origin)
            return
        try:
            self._body_read = True
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except Exception:  # noqa: BLE001
            self._send(400, {"error": "invalid json"}, origin)
            return
        path = self.path.rstrip("/")
        api: LocalServer = self.server.api  # type: ignore[attr-defined]
        cmd = {"/add": "add", "/grab": "grab", "/show": "show", "/take": "take"}.get(path)
        if not cmd:
            self._send(404, {"error": "not found"}, origin)
            return
        body = {k: v for k, v in body.items() if not str(k).startswith("_")}     # (never "_trusted" from here)
        reply = api.handle({**body, "cmd": cmd})
        self._send(reply.pop("status", 200), reply, origin)


def api_route(method: str, parts: list[str], body: dict, query: dict) -> dict | None:
    """REST path -> a request for LocalServer.handle (see API.md)."""
    n = len(parts)
    if method == "GET" and parts == ["ping"]:
        return {"cmd": "ping"}
    if parts[:1] == ["downloads"]:
        if method == "GET" and n == 1:
            return {"cmd": "list", "status_filter": query.get("status", "")}
        if method == "GET" and n == 2:
            return {"cmd": "status", "id": parts[1]}
        if method == "POST" and n == 1:
            return {**body, "cmd": "add", "ask": bool(body.get("ask", False))}
        if method == "POST" and n == 3 and parts[2] in ("pause", "resume", "remove"):
            return {"cmd": parts[2], "id": parts[1], "delete_file": bool(body.get("delete_file"))}
        if method == "DELETE" and n == 2:
            return {"cmd": "remove", "id": parts[1], "delete_file": query.get("delete_file") in ("1", "true")}
    if method == "POST" and parts in (["pause-all"], ["resume-all"]):
        return {"cmd": parts[0][:-4], "id": "all"}
    if parts[:1] == ["queues"]:
        if method == "GET" and n == 1:
            return {"cmd": "queues"}
        if method == "POST" and n == 3 and parts[2] in ("start", "stop"):
            return {"cmd": "queue", "name": "" if parts[1].lower() == "main" else parts[1], "action": parts[2]}
    return None


def summary(item, manager=None) -> dict:
    """What the API and the command line show for one download."""
    return {"id": item.id, "url": item.url, "filename": item.filename, "folder": item.save_dir,
            "status": item.status, "kind": item.kind, "category": item.category, "queue": item.queue or "main",
            "size": item.size, "downloaded": item.downloaded, "progress": round(item.progress, 1),
            "speed": round(manager.speed_of(item.id)) if manager else 0, "error": item.error,
            "added": item.created_at, "finished": item.finished_at}


def _folder(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        return ""
    p = os.path.expandvars(os.path.expanduser(value.strip()))
    return os.path.normpath(p) if os.path.isabs(p) else ""


class LocalServer:
    def __init__(self, port: int, bridge=None, manager=None,
                 on_add=None, on_grab=None, on_show=None, settings=None, on_take=None):
        self.port = port
        self.settings = settings
        # the old extension routes on the HTTP port: only when that switch is on (always without settings – tests)
        self.legacy = settings is None or bool(settings.http_api)
        self.ipc = None
        from .browser_link import BrowserLinks
        self.browsers = BrowserLinks()          # extensions that stay connected (logins for links added in the app)
        self.bridge = bridge
        self.manager = manager
        self._on_add, self._on_grab, self._on_show, self._on_take = on_add, on_grab, on_show, on_take
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    # ----------------------------------------------------------- dispatch
    def handle(self, msg: dict) -> dict:
        """One request from any door: {"cmd": …} -> reply ("status" = HTTP status for the port, else 200)."""
        cmd = msg.get("cmd")
        try:
            if cmd == "ping":
                return {"app": APP_ID, "version": __version__}
            if cmd == "add":
                req = self.clean_add(msg)
                if not req["urls"]:
                    return {"error": "no valid links", "status": 400}
                if msg.get("_trusted") and self.manager is not None and not req["ask"]:
                    return self._add_now(req)
                if not msg.get("_trusted") and self.manager is not None and \
                        self.manager.offer_link(req, self.on_add):   # (Phase 134: a download waits for this link)
                    return {"ok": True, "count": 1}
                self.on_add(req)
                return {"ok": True, "count": len(req["urls"])}
            if cmd in ("list", "status", "pause", "resume", "remove", "queue", "queues"):
                if not msg.get("_trusted"):
                    return {"error": "forbidden", "status": 403}
                if self.manager is None:
                    return {"error": "not available", "status": 503}
                return self._manage(cmd, msg)
            if cmd == "grab":
                url = msg.get("url")
                if not _valid_url(url):
                    return {"error": "bad url", "status": 400}
                links = msg.get("links") or []
                links = [x for x in links if _valid_url(x)][:5000] if isinstance(links, list) else []
                self.on_grab({"url": url, "cookies": str(msg.get("cookies", ""))[:20000],
                              "links": links, "images": bool(msg.get("images"))})
                return {"ok": True}
            if cmd == "take":                              # Phase 142: the one thing pointed at in the browser
                from . import take
                req = take.clean(msg)
                if req is None:
                    return {"error": "bad url", "why": "No file here", "how": "Point at a file, a picture or a video.",
                            "status": 400}
                self.on_take(req)
                return {"ok": True}
            if cmd == "show":
                self.on_show()
                return {"ok": True}
            if cmd == "article":
                return self._article(msg)
            return {"error": "unknown request", "status": 404}
        except Exception:  # noqa: BLE001
            log.exception("api error")
            # (no exception text to the caller – it can contain paths or other details: G21, Phase 26)
            return {"error": "internal error – see udp.log", "status": 500}

    def _article(self, msg: dict) -> dict:
        """Phase 37 – the extension's "Save this article": the page as the browser showed it (scripts, styles and
        hidden parts already taken out there) becomes an article entry in the download list (PDF / EPUB)."""
        url = msg.get("url")
        html = msg.get("html")
        if not _valid_url(url) or not str(url).lower().startswith(("http://", "https://")):
            return {"error": "bad url", "status": 400}
        if not isinstance(html, str) or not html.strip() or len(html) > 1_500_000:
            return {"error": "no page", "status": 400}
        if self.manager is None:
            return {"error": "not available", "status": 503}
        import uuid
        from .engine.article_engine import snapshot_dir
        from .models import Kind
        path = os.path.join(snapshot_dir(), uuid.uuid4().hex + ".html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        fmt = msg.get("format") if msg.get("format") in ("pdf", "epub") else ""
        try:
            item = self.manager.add(url, kind=Kind.ARTICLE.value, snapshot=path, article_format=fmt,
                                    referer=url, cookies=str(msg.get("cookies", ""))[:20000], cookie_url=url,
                                    user_agent=str(msg.get("user_agent", ""))[:500])
        except Exception:
            os.remove(path)
            raise
        return {"ok": True, "id": item.id}

    # ---------------------------------------------------- the automation API / command line
    def api_token(self) -> str:
        s = self.settings
        return s.api_token if s is not None and s.api_enabled and len(s.api_token or "") >= 16 else ""

    def _add_now(self, req: dict) -> dict:
        m = self.manager
        queue = req["queue"] if m.queue_conf(req["queue"]) else ""
        start = req["start"] if req["start"] is not None else not queue
        ids = []
        for u in req["urls"]:
            item = m.add(u, kind=req["kind"], referer=req["referer"], cookies=req["cookies"],
                         cookie_url=req["cookie_url"], streams=req["streams"],
                         user_agent=req["user_agent"], filename=req["filename"] or None,
                         save_dir=req["folder"] or None, queue=queue, start_now=bool(start), again=True)
            ids.append(item.id)
        return {"ok": True, "count": len(ids), "ids": ids}

    def _find(self, ident: str):
        m = self.manager
        if ident in m.items:
            return m.items[ident]
        hits = [i for i in m.list_items() if ident and len(ident) >= 4 and i.id.startswith(ident)]
        return hits[0] if len(hits) == 1 else None

    def _manage(self, cmd: str, msg: dict) -> dict:
        m = self.manager
        if cmd == "list":
            want = str(msg.get("status_filter") or "")
            return {"downloads": [summary(i, m) for i in m.list_items() if not want or i.status == want]}
        if cmd == "queues":
            return {"queues": [{"name": "main", "running": m.queue_running, "max_parallel": m.settings.max_parallel}]
                    + [{"name": n, "running": m.queue_running_for(n),
                        "max_parallel": int((m.queue_conf(n) or {}).get("max_parallel") or 1)}
                       for n in m.queue_names()]}
        if cmd == "queue":
            name = str(msg.get("name") or "")
            if name and not m.queue_conf(name):
                return {"error": f"no queue called {name!r}", "status": 404}
            m.set_queue_running(name, msg.get("action") == "start", pause_running=msg.get("action") == "stop")
            return {"ok": True}
        ident = str(msg.get("id") or "")
        if ident == "all" and cmd in ("pause", "resume"):
            (m.pause_all if cmd == "pause" else m.resume_all)()
            return {"ok": True}
        item = self._find(ident)
        if item is None:
            return {"error": "no such download", "status": 404}
        if cmd == "status":
            return {"download": summary(item, m)}
        if cmd == "pause":
            m.pause(item.id)
        elif cmd == "resume":
            m.start(item.id)
        elif cmd == "remove":
            m.remove(item.id, delete_file=bool(msg.get("delete_file")))
        return {"ok": True, "id": item.id}

    def on_add(self, req: dict):
        if self._on_add:
            self._on_add(req)
        elif self.bridge is not None:
            self.bridge.add_request.emit(req)
            self.bridge.show_window.emit() if req.get("ask", True) else None
        elif self.manager is not None:
            for u in req["urls"]:
                self.manager.add(u, referer=req.get("referer", ""), cookies=req.get("cookies", ""))

    def on_grab(self, req: dict):
        if self._on_grab:
            self._on_grab(req)
        elif self.bridge is not None:
            self.bridge.grab_request.emit(req)

    def on_take(self, req: dict):
        if self._on_take:
            self._on_take(req)
        elif self.bridge is not None:
            self.bridge.take_request.emit(req)

    def on_show(self):
        if self._on_show:
            self._on_show()
        elif self.bridge is not None:
            self.bridge.show_window.emit()

    @staticmethod
    def clean_add(body: dict) -> dict:
        from . import streams
        from .utils import extract_urls, sanitize_filename
        urls = body.get("urls") or ([body["url"]] if body.get("url") else [])
        if body.get("text"):
            urls = list(urls) + extract_urls(str(body["text"]))
        if not isinstance(urls, list):
            urls = []
        urls = [u.strip() for u in urls if _valid_url(u)][:MAX_URLS]
        kind = body.get("kind") if body.get("kind") in ("http", "media") else None
        return {
            "urls": list(dict.fromkeys(urls)),
            "referer": str(body.get("referer", ""))[:4000],
            "cookies": str(body.get("cookies", ""))[:20000],
            # whose login the cookies are: they only ever go to that website (Phase 26). Older extensions don't
            # say – their cookies belong to the first link.
            "cookie_url": (body["cookie_url"] if _valid_url(body.get("cookie_url")) else
                           (urls[0] if urls else "")),
            # (a name only – never a path: "..\\..\\Startup\\x.exe" must not leave the download folder)
            "filename": sanitize_filename(os.path.basename(str(body.get("filename", "")).replace("\\", "/")),
                                          "")[:300] if body.get("filename") else "",
            "user_agent": str(body.get("user_agent", ""))[:1000],
            "kind": kind,
            "streams": streams.clean(body.get("streams")),        # (Phase 134: what the page's player loaded)
            "ask": bool(body.get("ask", True)),
            # (trusted doors only – the automation API and the command line; an absolute folder)
            "folder": _folder(body.get("folder")) if body.get("_trusted") else "",
            "queue": str(body.get("queue") or "")[:100],
            "start": body.get("start") if isinstance(body.get("start"), bool) else None,
        }

    # ------------------------------------------------------------ control
    def start_ipc(self) -> bool:
        from .ipc import IpcServer
        self.ipc = IpcServer(self.handle, attach=self.browsers.attach)
        return self.ipc.start()

    def start(self) -> bool:
        """The HTTP port (only when switched on in Settings)."""
        try:
            self.httpd = _OwnPortServer(("127.0.0.1", self.port), _Handler)
        except OSError:
            return False
        self.httpd.daemon_threads = True
        self.httpd.api = self  # type: ignore[attr-defined]
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="udp-api")
        self.thread.start()
        return True

    def stop(self):
        if self.ipc is not None:
            self.ipc.stop()
            self.ipc = None
        self.browsers.close()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


def send_to_running(port: int, payload: dict, timeout: float = 1.5) -> bool:
    """If another copy of the app is running, hand it links (or ask it to show) and return True.
    Through the private channel; the HTTP port only for a running copy of an older version."""
    from . import ipc
    msg = {"cmd": "add" if payload.get("urls") else "show", **(payload or {})}
    pong = ipc.request({"cmd": "ping"}, timeout=timeout)
    if pong and pong.get("app") == APP_ID:
        reply = ipc.request(msg, timeout=5)
        return bool(reply and reply.get("ok"))
    if not port:
        return False
    # never go through a system/env proxy for localhost
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/ping", headers={"X-UDP": "1"})
        with opener.open(req, timeout=timeout) as r:
            if json.loads(r.read().decode()).get("app") != APP_ID:
                return False
        path = "/add" if payload.get("urls") else "/show"
        data = json.dumps(payload or {"show": True}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST",
                                     headers={"X-UDP": "1", "Content-Type": "application/json"})
        with opener.open(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False
