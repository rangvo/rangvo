"""DLNA / UPnP on the home network (Phase 24, point 3.5) – standard library only.

1. Casting to DLNA smart TVs and players (Samsung, LG, Sony, Philips, Kodi, VLC…): `discover()` finds "media
   renderers" with SSDP, `Renderer` tells one to play a link (AVTransport: SetAVTransportURI / Play / Pause / Seek /
   Stop, RenderingControl: volume). The file itself is served by the Player's CastServer (an unguessable link per
   file), exactly like Chromecast casting.
2. A small DLNA media server (`MediaServer`) that shows one folder (the download folder by default) to TVs and
   phones on the home network: read-only, video / music / pictures only, never anything outside that folder, and
   only for devices with a private (home-network) address. Off by default – Settings → Remote.

Security: answers from the network are untrusted. A renderer's description is only fetched from the address that
answered the search (no fetching of other hosts), only from private addresses, and at most 256 KB is read.
"""
from __future__ import annotations

import base64
import html
import http.server
import ipaddress
import logging
import mimetypes
import os
import re
import socket
import socketserver
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from types import SimpleNamespace
from xml.etree import ElementTree as ET

log = logging.getLogger(__name__)

SSDP_ADDR = ("239.255.255.250", 1900)
AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RCS = "urn:schemas-upnp-org:service:RenderingControl:1"
CDS = "urn:schemas-upnp-org:service:ContentDirectory:1"
CMS = "urn:schemas-upnp-org:service:ConnectionManager:1"
RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
SERVER = "urn:schemas-upnp-org:device:MediaServer:1"
MAX_XML = 256 * 1024
DLNA_FLAGS = "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
MEDIA_EXTS = {
    ".mp4", ".m4v", ".mkv", ".webm", ".avi", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp", ".flv",
    ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
}
_EXTRA_TYPES = {".mkv": "video/x-matroska", ".webm": "video/webm", ".m4a": "audio/mp4", ".flac": "audio/flac",
                ".opus": "audio/ogg", ".ts": "video/mp2t", ".m2ts": "video/mp2t", ".webp": "image/webp"}


def mime_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return _EXTRA_TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def is_home_address(host: str) -> bool:
    """Private, link-local or this PC – the only addresses we talk to or answer."""
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_link_local or ip.is_loopback


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(el, name: str):
    for c in el.iter():
        if _local(c.tag) == name:
            return c
    return None


def _text(el, name: str) -> str:
    c = _find(el, name)
    return (c.text or "").strip() if c is not None else ""


def _fetch(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 4.0) -> bytes:
    host = urllib.parse.urlsplit(url).hostname or ""
    if not url.startswith("http://") or not is_home_address(host):
        raise ValueError(f"not a home-network address: {url[:80]}")
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # (never through a proxy)
    with opener.open(req, timeout=timeout) as r:
        return r.read(MAX_XML + 1)[:MAX_XML]


# ====================================================================== casting to a TV
def search(st: str = RENDERER, timeout: float = 3.0, mx: int = 2) -> list[tuple[str, str]]:
    """SSDP search: [(LOCATION, answering address)] – each LOCATION only once."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           f"MX: {mx}\r\nST: {st}\r\nUSER-AGENT: Rangvo UPnP/1.0\r\n\r\n").encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.settimeout(0.3)
    found: dict[str, str] = {}
    try:
        try:
            from .player_core import lan_ip
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip()))
        except OSError:
            pass
        for _ in range(2):
            sock.sendto(msg, SSDP_ADDR)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            loc = parse_ssdp(data).get("location", "")
            if loc and loc not in found and (urllib.parse.urlsplit(loc).hostname or "") == addr[0] \
                    and is_home_address(addr[0]):
                found[loc] = addr[0]
    finally:
        sock.close()
    return list(found.items())


def parse_ssdp(data: bytes) -> dict:
    lines = data.decode("utf-8", "replace").split("\r\n")
    out = {"_start": lines[0] if lines else ""}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


class Renderer:
    """One DLNA TV / player. Has the same few controls as a Chromecast in player_core.CastSession."""

    def __init__(self, location: str, name: str = "", model: str = "", avt: str = "", rcs: str = ""):
        self.location, self.avt_url, self.rcs_url = location, avt, rcs
        self.cast_info = SimpleNamespace(friendly_name=name or "TV", model_name=(model + " (DLNA)").strip())
        self.uri = ""

    def __repr__(self):
        return f"<Renderer {self.cast_info.friendly_name} {self.location}>"

    @classmethod
    def from_description(cls, location: str, xml: bytes) -> "Renderer | None":
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            return None
        base = _text(root, "URLBase") or location
        avt = rcs = ""
        for svc in root.iter():
            if _local(svc.tag) != "service":
                continue
            st, ctl = _text(svc, "serviceType"), _text(svc, "controlURL")
            if st.startswith("urn:schemas-upnp-org:service:AVTransport:") and not avt:
                avt = urllib.parse.urljoin(base, ctl)
            elif st.startswith("urn:schemas-upnp-org:service:RenderingControl:") and not rcs:
                rcs = urllib.parse.urljoin(base, ctl)
        if not avt:
            return None
        # (the control address must stay on the device that answered)
        host = urllib.parse.urlsplit(location).hostname
        if urllib.parse.urlsplit(avt).hostname != host:
            return None
        if rcs and urllib.parse.urlsplit(rcs).hostname != host:
            rcs = ""
        return cls(location, _text(root, "friendlyName"), _text(root, "modelName"), avt, rcs)

    # ------------------------------------------------------------------ SOAP
    def _soap(self, url: str, service: str, action: str, args: dict) -> ET.Element:
        body = "".join(f"<{k}>{html.escape(str(v), quote=False)}</{k}>" for k, v in args.items())
        env = ('<?xml version="1.0" encoding="utf-8"?>'
               '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
               's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
               f'<u:{action} xmlns:u="{service}">{body}</u:{action}></s:Body></s:Envelope>').encode()
        try:
            data = _fetch(url, env, {"Content-Type": 'text/xml; charset="utf-8"',
                                     "SOAPAction": f'"{service}#{action}"'}, timeout=8)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"the TV refused {action} (HTTP {e.code})") from None
        return ET.fromstring(data)

    def _avt(self, action: str, **args) -> ET.Element:
        return self._soap(self.avt_url, AVT, action, {"InstanceID": 0, **args})

    def connect(self) -> None:
        self._avt("GetTransportInfo")                      # (is it there and answering?)

    def play(self, url: str, content_type: str, title: str) -> None:
        self.uri = url
        try:
            self._avt("Stop")
        except Exception:  # noqa: BLE001 - nothing was playing
            log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
        self._avt("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=didl_item(url, content_type, title))
        self._avt("Play", Speed=1)

    def state(self) -> str:
        return _text(self._avt("GetTransportInfo"), "CurrentTransportState")

    def toggle(self) -> None:
        if self.state() == "PLAYING":
            self._avt("Pause")
        else:
            self._avt("Play", Speed=1)

    def seek(self, secs: float) -> None:
        s = max(0, int(secs))
        self._avt("Seek", Unit="REL_TIME", Target=f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}")

    def position(self) -> tuple[float, float]:
        r = self._avt("GetPositionInfo")
        return hms(_text(r, "RelTime")), hms(_text(r, "TrackDuration"))

    def volume(self, v: float) -> None:
        if self.rcs_url:
            self._soap(self.rcs_url, RCS, "SetVolume", {"InstanceID": 0, "Channel": "Master",
                                                        "DesiredVolume": int(max(0.0, min(1.0, v)) * 100)})

    def stop(self) -> None:
        self._avt("Stop")


def hms(t: str) -> float:
    m = re.match(r"(\d+):(\d\d):(\d\d)(?:\.\d+)?$", t or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else 0.0


def didl_item(url: str, content_type: str, title: str, obj_id: str = "0", parent: str = "-1",
              size: int | None = None) -> str:
    cls = {"video": "object.item.videoItem", "audio": "object.item.audioItem.musicTrack",
           "image": "object.item.imageItem.photo"}.get(content_type.split("/")[0], "object.item")
    pinfo = f"http-get:*:{content_type}:{DLNA_FLAGS}"
    size_attr = f' size="{size}"' if size is not None else ""
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            f'<item id="{html.escape(obj_id)}" parentID="{html.escape(parent)}" restricted="1">'
            f'<dc:title>{html.escape(title)}</dc:title><upnp:class>{cls}</upnp:class>'
            f'<res protocolInfo="{pinfo}"{size_attr}>{html.escape(url)}</res></item></DIDL-Lite>')


def discover(timeout: float = 3.0) -> list[Renderer]:
    out, lock = [], threading.Lock()

    def one(loc):
        try:
            r = Renderer.from_description(loc, _fetch(loc, timeout=3))
        except Exception:  # noqa: BLE001 - a device that doesn't answer properly is skipped
            r = None
        if r:
            with lock:
                out.append(r)
    threads = [threading.Thread(target=one, args=(loc,), daemon=True) for loc, _a in search(RENDERER, timeout)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    return sorted(out, key=lambda r: r.cast_info.friendly_name.lower())


# ====================================================================== the media server
def _object_id(rel: str) -> str:
    return "0" if not rel else "p" + base64.urlsafe_b64encode(rel.encode("utf-8")).decode().rstrip("=")


def _rel_path(obj_id: str) -> str | None:
    if obj_id == "0":
        return ""
    if not obj_id.startswith("p"):
        return None
    try:
        raw = obj_id[1:]
        return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


class MediaServer:
    """Shares one folder with DLNA TVs and apps on the home network (read-only, media files only)."""

    def __init__(self, folder: str, port: int = 47125, name: str = "", udn: str = ""):
        self.root = os.path.realpath(folder)
        self.port = port
        self.name = name or f"Rangvo ({socket.gethostname()})"
        self.udn = "uuid:" + (udn or str(uuid.uuid4()))
        self.httpd = None
        self._ssdp = None
        self._stop = threading.Event()
        self.ip = "127.0.0.1"

    # ------------------------------------------------------------ files
    def resolve(self, obj_id: str) -> str | None:
        """The real path of an object id, only if it is inside the shared folder."""
        rel = _rel_path(obj_id)
        if rel is None:
            return None
        p = os.path.realpath(os.path.join(self.root, rel))
        if p != self.root and not p.startswith(self.root + os.sep):
            return None
        return p if os.path.exists(p) else None

    def children(self, folder: str) -> list[tuple[str, bool]]:
        try:
            names = sorted(os.listdir(folder), key=str.lower)
        except OSError:
            return []
        out = []
        for n in names:
            if n.startswith(".") or n.endswith((".udpart", ".part")):
                continue
            p = os.path.join(folder, n)
            if os.path.isdir(p):
                out.append((p, True))
            elif os.path.splitext(n)[1].lower() in MEDIA_EXTS:
                out.append((p, False))
        return out

    def _didl_for(self, path: str, is_dir: bool) -> str:
        rel = os.path.relpath(path, self.root)
        rel = "" if rel == "." else rel
        oid = _object_id(rel)
        parent = "-1" if not rel else _object_id(os.path.dirname(rel))
        title = html.escape(os.path.basename(path) if rel else self.name)
        if is_dir:
            n = len(self.children(path))
            return (f'<container id="{oid}" parentID="{parent}" restricted="1" childCount="{n}">'
                    f'<dc:title>{title}</dc:title><upnp:class>object.container.storageFolder</upnp:class>'
                    '</container>')
        ctype = mime_of(path)
        url = f"http://{self.ip}:{self.port}/media/{oid}/{urllib.parse.quote(os.path.basename(path))}"
        inner = didl_item(url, ctype, os.path.basename(path), oid, parent, os.path.getsize(path))
        return inner[inner.index("<item"):inner.rindex("</DIDL-Lite>")]

    def browse(self, obj_id: str, flag: str, start: int = 0, count: int = 0) -> tuple[str, int, int]:
        """(DIDL-Lite, number returned, total) for a Browse request."""
        path = self.resolve(obj_id)
        if path is None:
            raise KeyError(obj_id)
        if flag == "BrowseMetadata":
            parts, total = [self._didl_for(path, os.path.isdir(path))], 1
        else:
            kids = self.children(path) if os.path.isdir(path) else []
            total = len(kids)
            sel = kids[max(0, start):(start + count) if count else None]
            parts = [self._didl_for(p, d) for p, d in sel]
        didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
                + "".join(parts) + "</DIDL-Lite>")
        return didl, len(parts), total

    # ------------------------------------------------------------ XML documents
    def description(self) -> str:
        def svc(t, n):
            return (f"<service><serviceType>{t}</serviceType><serviceId>urn:upnp-org:serviceId:{n}</serviceId>"
                    f"<SCPDURL>/{n}.xml</SCPDURL><controlURL>/ctl/{n}</controlURL>"
                    f"<eventSubURL>/evt/{n}</eventSubURL></service>")
        return ('<?xml version="1.0" encoding="utf-8"?><root xmlns="urn:schemas-upnp-org:device-1-0">'
                '<specVersion><major>1</major><minor>0</minor></specVersion><device>'
                f'<deviceType>{SERVER}</deviceType><friendlyName>{html.escape(self.name)}</friendlyName>'
                '<manufacturer>Rangvo</manufacturer><modelName>Rangvo</modelName>'
                f'<UDN>{self.udn}</UDN><serviceList>{svc(CDS, "ContentDirectory")}'
                f'{svc(CMS, "ConnectionManager")}</serviceList></device></root>')

    @staticmethod
    def scpd(kind: str) -> str:
        def action(name, args):
            a = "".join(f"<argument><name>{n}</name><direction>{d}</direction>"
                        f"<relatedStateVariable>{v}</relatedStateVariable></argument>" for n, d, v in args)
            return f"<action><name>{name}</name><argumentList>{a}</argumentList></action>"

        def var(name, typ, events="no"):
            return f'<stateVariable sendEvents="{events}"><name>{name}</name><dataType>{typ}</dataType></stateVariable>'
        if kind == "ContentDirectory":
            actions = [action("Browse", [("ObjectID", "in", "A_ARG_TYPE_ObjectID"),
                                         ("BrowseFlag", "in", "A_ARG_TYPE_BrowseFlag"),
                                         ("Filter", "in", "A_ARG_TYPE_Filter"),
                                         ("StartingIndex", "in", "A_ARG_TYPE_Index"),
                                         ("RequestedCount", "in", "A_ARG_TYPE_Count"),
                                         ("SortCriteria", "in", "A_ARG_TYPE_SortCriteria"),
                                         ("Result", "out", "A_ARG_TYPE_Result"),
                                         ("NumberReturned", "out", "A_ARG_TYPE_Count"),
                                         ("TotalMatches", "out", "A_ARG_TYPE_Count"),
                                         ("UpdateID", "out", "A_ARG_TYPE_UpdateID")]),
                       action("GetSystemUpdateID", [("Id", "out", "SystemUpdateID")]),
                       action("GetSearchCapabilities", [("SearchCaps", "out", "SearchCapabilities")]),
                       action("GetSortCapabilities", [("SortCaps", "out", "SortCapabilities")])]
            vars_ = [var("A_ARG_TYPE_ObjectID", "string"), var("A_ARG_TYPE_BrowseFlag", "string"),
                     var("A_ARG_TYPE_Filter", "string"), var("A_ARG_TYPE_Index", "ui4"),
                     var("A_ARG_TYPE_Count", "ui4"), var("A_ARG_TYPE_SortCriteria", "string"),
                     var("A_ARG_TYPE_Result", "string"), var("A_ARG_TYPE_UpdateID", "ui4"),
                     var("SystemUpdateID", "ui4", "yes"), var("SearchCapabilities", "string"),
                     var("SortCapabilities", "string")]
        else:
            actions = [action("GetProtocolInfo", [("Source", "out", "SourceProtocolInfo"),
                                                  ("Sink", "out", "SinkProtocolInfo")]),
                       action("GetCurrentConnectionIDs", [("ConnectionIDs", "out", "CurrentConnectionIDs")])]
            vars_ = [var("SourceProtocolInfo", "string", "yes"), var("SinkProtocolInfo", "string", "yes"),
                     var("CurrentConnectionIDs", "string", "yes")]
        return ('<?xml version="1.0" encoding="utf-8"?><scpd xmlns="urn:schemas-upnp-org:service-1-0">'
                '<specVersion><major>1</major><minor>0</minor></specVersion>'
                f'<actionList>{"".join(actions)}</actionList>'
                f'<serviceStateTable>{"".join(vars_)}</serviceStateTable></scpd>')

    def control(self, service: str, action: str, args: dict) -> dict:
        if service == "ContentDirectory":
            if action == "Browse":
                start, count = int(args.get("StartingIndex") or 0), int(args.get("RequestedCount") or 0)
                didl, n, total = self.browse(args.get("ObjectID", "0"), args.get("BrowseFlag", "BrowseDirectChildren"),
                                             start, count)
                return {"Result": didl, "NumberReturned": n, "TotalMatches": total, "UpdateID": 1}
            if action == "GetSystemUpdateID":
                return {"Id": 1}
            if action == "GetSearchCapabilities":
                return {"SearchCaps": ""}
            if action == "GetSortCapabilities":
                return {"SortCaps": ""}
        if service == "ConnectionManager":
            if action == "GetProtocolInfo":
                types = sorted({mime_of("x" + e) for e in MEDIA_EXTS})
                return {"Source": ",".join(f"http-get:*:{t}:*" for t in types), "Sink": ""}
            if action == "GetCurrentConnectionIDs":
                return {"ConnectionIDs": "0"}
        raise KeyError(action)

    # ------------------------------------------------------------ running
    def start(self) -> bool:
        from .player_core import lan_ip
        self.ip = lan_ip()
        srv = self

        class Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        try:
            self.httpd = Srv(("0.0.0.0", self.port), _make_handler(srv))
        except OSError as e:
            log.warning("DLNA server: port %s not available (%s)", self.port, e)
            return False
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="dlna-http").start()
        self._stop.clear()
        threading.Thread(target=self._ssdp_loop, daemon=True, name="dlna-ssdp").start()
        log.info("DLNA server: sharing %s on %s:%s", self.root, self.ip, self.port)
        return True

    def stop(self) -> None:
        self._stop.set()
        try:
            self._notify("ssdp:byebye")
        except OSError:
            pass
        if self._ssdp is not None:
            try:
                self._ssdp.close()
            except OSError:
                pass
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    @property
    def location(self) -> str:
        return f"http://{self.ip}:{self.port}/description.xml"

    def _targets(self) -> list[tuple[str, str]]:
        return [("upnp:rootdevice", f"{self.udn}::upnp:rootdevice"), (self.udn, self.udn),
                (SERVER, f"{self.udn}::{SERVER}"), (CDS, f"{self.udn}::{CDS}"), (CMS, f"{self.udn}::{CMS}")]

    def ssdp_answers(self, request: bytes) -> list[bytes]:
        """Replies to one M-SEARCH (empty when it isn't for us)."""
        h = parse_ssdp(request)
        if not h["_start"].upper().startswith("M-SEARCH") or "ssdp:discover" not in h.get("man", ""):
            return []
        st = h.get("st", "")
        out = []
        for nt, usn in self._targets():
            if st in ("ssdp:all", nt):
                out.append(("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nEXT:\r\n"
                            f"LOCATION: {self.location}\r\nSERVER: Windows UPnP/1.0 Rangvo/1\r\n"
                            f"ST: {nt}\r\nUSN: {usn}\r\n\r\n").encode())
        return out

    def _notify(self, nts: str) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.ip))
            except OSError:
                pass
            for nt, usn in self._targets():
                msg = (f"NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nCACHE-CONTROL: max-age=1800\r\n"
                       f"LOCATION: {self.location}\r\nNT: {nt}\r\nNTS: {nts}\r\n"
                       f"SERVER: Windows UPnP/1.0 Rangvo/1\r\nUSN: {usn}\r\n\r\n")
                sock.sendto(msg.encode(), SSDP_ADDR)
        finally:
            sock.close()

    def _ssdp_loop(self) -> None:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", SSDP_ADDR[1]))
            mreq = struct.pack("4s4s", socket.inet_aton(SSDP_ADDR[0]), socket.inet_aton(self.ip))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            s.settimeout(1.0)
            self._ssdp = s
        except OSError as e:
            log.warning("DLNA server: can't listen for searches (%s) – TVs may not find it by themselves", e)
            return
        last = 0.0
        while not self._stop.is_set():
            if time.monotonic() - last > 600:
                last = time.monotonic()
                try:
                    self._notify("ssdp:alive")
                except OSError:
                    pass
            try:
                data, addr = s.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                return
            if not is_home_address(addr[0]):
                continue
            for reply in self.ssdp_answers(data):
                try:
                    s.sendto(reply, addr)
                except OSError:
                    pass


def _make_handler(srv: MediaServer):
    from .player_core import _MediaHandler, host_header_ok

    class Handler(_MediaHandler):
        server_version = "Rangvo-DLNA"
        cors = False              # (no web page may read the shared folder – Phase 26)

        def _allowed(self) -> bool:
            # home-network devices only, and the request must name this PC (blocks DNS rebinding – Phase 26)
            if is_home_address(self.client_address[0]) and host_header_ok(self):
                return True
            self.send_error(403)
            return False

        def _xml(self, text: str, code: int = 200):
            data = text.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", 'text/xml; charset="utf-8"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _file(self):                                  # (used by _MediaHandler.do_GET)
            parts = urllib.parse.unquote(self.path).split("/")
            if len(parts) < 3 or parts[1] != "media":
                return None
            p = srv.resolve(parts[2])
            if not p or not os.path.isfile(p) or os.path.splitext(p)[1].lower() not in MEDIA_EXTS:
                return None
            return p

        def do_GET(self, head: bool = False):  # noqa: N802
            if not self._allowed():
                return
            path = self.path.split("?")[0]
            if path == "/description.xml":
                return self._xml(srv.description())
            if path in ("/ContentDirectory.xml", "/ConnectionManager.xml"):
                return self._xml(srv.scpd(path[1:-4]))
            return super().do_GET(head)

        def do_HEAD(self):  # noqa: N802
            self.do_GET(head=True)

        def do_SUBSCRIBE(self):  # noqa: N802  (no events – accepted so TVs don't give up)
            if not self._allowed():
                return
            self.send_response(200)
            self.send_header("SID", "uuid:" + str(uuid.uuid4()))
            self.send_header("TIMEOUT", "Second-1800")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):  # noqa: N802
            if not self._allowed():
                return
            service = self.path.split("?")[0].rsplit("/", 1)[-1]
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if not (0 < n <= MAX_XML):
                return self.send_error(400)
            action = (self.headers.get("SOAPACTION") or "").strip('"').rsplit("#", 1)[-1]
            try:
                body = ET.fromstring(self.rfile.read(n))
                call = next((c for c in body.iter() if _local(c.tag) == action), None)
                args = {_local(c.tag): (c.text or "") for c in call} if call is not None else {}
                result = srv.control(service, action, args)
            except (KeyError, ValueError, ET.ParseError):
                return self._xml(_soap_fault(), 500)
            urn = CDS if service == "ContentDirectory" else CMS
            out = "".join(f"<{k}>{html.escape(str(v), quote=False)}</{k}>" for k, v in result.items())
            self._xml('<?xml version="1.0" encoding="utf-8"?>'
                      '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                      's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                      f'<u:{action}Response xmlns:u="{urn}">{out}</u:{action}Response></s:Body></s:Envelope>')
    return Handler


def _soap_fault() -> str:
    return ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
            '<s:Body><s:Fault><faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring><detail>'
            '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>701</errorCode>'
            '<errorDescription>No such object</errorDescription></UPnPError></detail></s:Fault></s:Body>'
            '</s:Envelope>')
