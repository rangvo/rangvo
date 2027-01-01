"""IPTV: channel lists (M3U / M3U8 playlists and Xtream Codes logins) and the TV guide (XMLTV EPG).

No channels come with the app – the user adds their own subscription or free public lists.
Everything downloaded is cached in <data>/iptv so the channel list opens instantly and works offline;
it is refreshed in the background when older than REFRESH_HOURS.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from . import paths

REFRESH_HOURS = 12
MAX_PLAYLIST_BYTES = 200_000_000
MAX_EPG_BYTES = 600_000_000
EPG_HOURS_BACK, EPG_HOURS_AHEAD = 3, 48
EPG_DAYS_CATCHUP = 7                       # Phase 145b: how far back the guide is kept for channels with catch-up


class IptvError(Exception):
    pass


@dataclass
class Channel:
    name: str
    url: str
    group: str = ""
    logo: str = ""
    tvg_id: str = ""
    source: str = ""
    headers: dict = field(default_factory=dict)   # User-Agent / Referer the provider asks for
    # Phase 145b: what was on before (catch-up), and what this is
    catchup: str = ""                             # "", default, append, shift, flussonic, xc, vod
    catchup_source: str = ""
    catchup_days: float = 0.0
    catchup_shift: float = 0.0                    # seconds added to the times in the link (the server's own clock)
    kind: str = "live"                            # live | radio | film | series | episode
    num: str = ""                                 # the provider's number of it (Xtream)

    @property
    def key(self) -> str:
        """Stable id for favourites/recent: survives changing tokens in the link."""
        return f"{self.source}|{self.name}"


@dataclass
class Programme:
    start: float
    stop: float
    title: str
    desc: str = ""


# ---------------------------------------------------------------------------- M3U
_ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def _split_extinf(line: str) -> tuple[dict, str]:
    """'#EXTINF:-1 tvg-id="a" group-title="News",BBC One' -> ({'tvg-id': 'a', ...}, 'BBC One')."""
    body = line.split(":", 1)[1] if ":" in line else ""
    # the name follows the first comma that is outside quotes
    inq, cut = False, -1
    for i, ch in enumerate(body):
        if ch == '"':
            inq = not inq
        elif ch == "," and not inq:
            cut = i
            break
    head, name = (body[:cut], body[cut + 1:]) if cut >= 0 else (body, "")
    attrs = {k.lower(): v.strip() for k, v in _ATTR.findall(head)}
    return attrs, name.strip()


def _pipe_headers(url: str) -> tuple[str, dict]:
    """Kodi style 'http://x/stream.m3u8|User-Agent=abc&Referer=http://y' -> (url, headers)."""
    if "|" not in url:
        return url, {}
    base, _sep, extra = url.partition("|")
    headers = {}
    for part in extra.split("&"):
        k, _s, v = part.partition("=")
        if k and v:
            from urllib.parse import unquote
            headers[_header_name(k)] = unquote(v)
    return base.strip(), headers


def _header_name(k: str) -> str:
    low = k.strip().lower()
    return {"user-agent": "User-Agent", "http-user-agent": "User-Agent", "referer": "Referer",
            "referrer": "Referer", "http-referrer": "Referer", "http-referer": "Referer", "origin": "Origin",
            "cookie": "Cookie"}.get(low, k.strip())


_CATCHUP = {"default": "default", "append": "append", "shift": "shift", "timeshift": "shift", "archive": "shift",
            "flussonic": "flussonic", "flussonic-hls": "flussonic", "flussonic-ts": "flussonic", "fs": "flussonic",
            "xc": "xc", "vod": "vod"}
INFO: dict[tuple, dict] = {}              # (server, user) -> {"max": connections allowed, "shift": seconds}


def _number(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def parse_m3u(text: str, source: str = "") -> tuple[list[Channel], dict]:
    """Channels and the playlist's header attributes (e.g. the TV guide link in url-tvg / x-tvg-url)."""
    chans: list[Channel] = []
    header: dict = {}
    attrs: dict | None = None
    name = ""
    group = ""
    headers: dict = {}
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        up = line.upper()
        if up.startswith("#EXTM3U"):
            header.update({k.lower(): v for k, v in _ATTR.findall(line)})
        elif up.startswith("#EXTINF"):
            attrs, name = _split_extinf(line)
            group, headers = attrs.get("group-title", ""), {}
            if attrs.get("user-agent"):
                headers["User-Agent"] = attrs["user-agent"]
            if attrs.get("referer") or attrs.get("referrer"):
                headers["Referer"] = attrs.get("referer") or attrs.get("referrer")
        elif up.startswith("#EXTGRP:"):
            group = group or line.split(":", 1)[1].strip()
        elif up.startswith("#EXTVLCOPT:"):
            k, _s, v = line.split(":", 1)[1].partition("=")
            if k.strip().lower() in ("http-user-agent", "http-referrer", "http-referer", "http-origin"):
                headers[_header_name(k.replace("http-origin", "origin"))] = v.strip()
        elif up.startswith("#EXTHTTP:"):
            try:
                headers.update({_header_name(k): str(v) for k, v in json.loads(line.split(":", 1)[1]).items()})
            except (ValueError, AttributeError):
                pass
        elif line.startswith("#"):
            continue
        else:
            url, pipe = _pipe_headers(line)
            a = attrs or {}
            h = {k: header.get(k, "") for k in ("catchup", "catchup-type", "catchup-source", "catchup-days", "catchup-correction")}
            back = {**h, **{k: v for k, v in a.items() if v}}
            mode = (back.get("catchup") or back.get("catchup-type") or "").strip().lower()
            if not mode and a.get("timeshift", "").replace(".", "").strip("0"):          # (an older way to say "shift")
                mode, back["catchup-days"] = "shift", a["timeshift"]
            mode = _CATCHUP.get(mode, "")
            chans.append(Channel(catchup=mode, catchup_source=back.get("catchup-source", "") if mode else "",
                                 catchup_days=_number(back.get("catchup-days")) or 3.0 if mode else 0.0,
                                 catchup_shift=_number(back.get("catchup-correction")) * 3600 if mode else 0.0,
                                 name=name or a.get("tvg-name") or url.rsplit("/", 1)[-1], url=url,
                                 group=group, logo=a.get("tvg-logo", ""), tvg_id=a.get("tvg-id", ""),
                                 source=source, headers={**headers, **pipe}))
            attrs, name, group, headers = None, "", "", {}
    return chans, header


def epg_link(header: dict) -> str:
    link = header.get("url-tvg") or header.get("x-tvg-url") or header.get("tvg-url") or ""
    return link.split(",")[0].strip()


# ---------------------------------------------------------------------------- Xtream Codes
def xtream_base(server: str) -> str:
    s = server.strip().rstrip("/")
    if not re.match(r"^https?://", s, re.I):
        s = "http://" + s
    return re.sub(r"/(player_api\.php|get\.php).*$", "", s)


def xtream_channels(client, server: str, user: str, password: str, source: str = "") -> list[Channel]:
    base = xtream_base(server)
    q = f"username={quote(user, safe='')}&password={quote(password, safe='')}"
    r = client.get(f"{base}/player_api.php?{q}")
    if r.status_code in (401, 403):
        raise IptvError("The provider refused the login (check user name and password)")
    r.raise_for_status()
    try:
        info = r.json()
    except ValueError as e:
        raise IptvError("This server doesn't look like an Xtream Codes server") from e
    ui = (info or {}).get("user_info") or {}
    if str(ui.get("auth", "1")) == "0":
        raise IptvError("The provider refused the login (check user name and password)")
    if str(ui.get("status", "Active")).lower() not in ("active", ""):
        raise IptvError(f"The account is {ui.get('status')}")
    srv = info.get("server_info") or {}
    shift = 0.0                                       # (the archive's times are the server's own clock)
    try:
        here = datetime.strptime(str(srv["time_now"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        shift = round((here - float(srv["timestamp_now"])) / 900) * 900.0
    except (KeyError, TypeError, ValueError):
        pass
    INFO[(base, user)] = {"max": int(_number(ui.get("max_connections"))), "shift": shift}
    cats = {str(c.get("category_id")): c.get("category_name", "")
            for c in (client.get(f"{base}/player_api.php?{q}&action=get_live_categories").json() or [])}
    streams = client.get(f"{base}/player_api.php?{q}&action=get_live_streams").json() or []
    formats = [str(f) for f in (ui.get("allowed_output_formats") or ["ts"])] or ["ts"]
    fmt = "ts" if "ts" in formats else ("m3u8" if "m3u8" in formats else "ts")
    out = []
    for s in streams:
        sid = s.get("stream_id")
        if sid is None:
            continue
        out.append(Channel(name=str(s.get("name") or sid).strip(), group=cats.get(str(s.get("category_id")), ""),
                           url=f"{base}/live/{quote(user, safe='')}/{quote(password, safe='')}/{sid}.{fmt}",
                           logo=s.get("stream_icon") or "", tvg_id=s.get("epg_channel_id") or "", source=source, num=str(sid),
                           **({"catchup": "xc", "catchup_days": _number(s.get("tv_archive_duration")) or 1.0, "catchup_shift": shift}
                              if str(s.get("tv_archive") or "0") not in ("0", "False") else {})))
    return out


def source_info(src: dict) -> dict:
    """What the provider said of this login: {"max": connections allowed (0 = not told), "shift": seconds}."""
    return INFO.get((xtream_base(src.get("url", "")), src.get("user", "")), {}) if src.get("kind") == "xtream" else {}


def xtream_epg(server: str, user: str, password: str) -> str:
    return f"{xtream_base(server)}/xmltv.php?username={quote(user, safe='')}&password={quote(password, safe='')}"


# ---------------------------------------------------------------------------- XMLTV guide
def _xmltv_time(s: str) -> float:
    """'20260929083000 +0530' -> epoch seconds."""
    s = (s or "").strip()
    m = re.match(r"(\d{12}(?:\d{2})?)\s*([+-]\d{4})?", s)
    if not m:
        return 0.0
    try:
        dt = datetime.strptime(m.group(1).ljust(14, "0"), "%Y%m%d%H%M%S")
    except ValueError:                           # e.g. month 13 in a broken guide: skip that programme
        return 0.0
    if m.group(2):
        sign = 1 if m.group(2)[0] == "+" else -1
        off = timedelta(hours=int(m.group(2)[1:3]), minutes=int(m.group(2)[3:5])) * sign
        return (dt - off).replace(tzinfo=timezone.utc).timestamp()
    return dt.replace(tzinfo=timezone.utc).timestamp()


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower().replace("&", "and"))


def parse_xmltv(data, wanted_ids: set[str] | None = None, wanted_names: set[str] | None = None,
                now: float | None = None, back: dict[str, float] | None = None) -> dict[str, list[Programme]]:
    """Programmes per channel id, only for the channels in the playlist and only around now, so even a
    500 MB guide fits in memory. `data` is bytes or a file path (.xml or .xml.gz).
    Channels without tvg-id are matched by name ("_name:<normalised>"). `back`: key -> seconds to keep from before now
    (channels with catch-up)."""
    if isinstance(data, (bytes, bytearray)):
        raw = io.BytesIO(data)
    else:
        raw = open(data, "rb")
    try:
        gz = raw.read(2) == b"\x1f\x8b"
        raw.seek(0)
        stream = gzip.GzipFile(fileobj=raw) if gz else raw
        return _parse_xmltv(stream, wanted_ids, wanted_names, time.time() if now is None else now, back or {})
    finally:
        raw.close()


def _parse_xmltv(stream, wanted_ids, wanted_names, now, back) -> dict[str, list[Programme]]:
    lo, hi = now - EPG_HOURS_BACK * 3600, now + EPG_HOURS_AHEAD * 3600
    names: dict[str, str] = {}                 # guide channel id -> normalised display name
    out: dict[str, list[Programme]] = {}
    wanted_names = wanted_names or set()
    root = None
    try:
        for ev, el in ET.iterparse(stream, events=("start", "end")):
            if ev == "start":
                if root is None:
                    root = el
                continue
            tag = el.tag
            if tag == "channel":
                dn = el.findtext("display-name") or ""
                names[el.get("id", "")] = _norm(dn)
            elif tag == "programme":
                cid = el.get("channel", "")
                keys = []
                if wanted_ids is None or cid in wanted_ids:
                    keys.append(cid)
                nm = names.get(cid)
                if nm and nm in wanted_names:
                    keys.append("_name:" + nm)
                start = _xmltv_time(el.get("start", "")) if keys else 0.0
                if start:
                    stop = _xmltv_time(el.get("stop", ""))       # 0 = not given: until the next programme
                    end = stop or start + 6 * 3600
                    if start <= hi and (end >= lo or any(end >= now - back.get(k, 0.0) for k in keys)):
                        p = Programme(start, stop, (el.findtext("title") or "").strip(),
                                      (el.findtext("desc") or "").strip()[:600])
                        for k in keys:
                            if end >= lo or end >= now - back.get(k, 0.0):
                                out.setdefault(k, []).append(p)
            else:
                continue
            el.clear()
            if root is not None:
                root.clear()                     # drop finished elements (keeps memory flat on big guides)
    except ET.ParseError as e:
        if not out:
            raise IptvError(f"The TV guide file is damaged: {e}") from e
    for lst in out.values():
        lst.sort(key=lambda p: p.start)
        for a, b in zip(lst, lst[1:] + [None]):
            if not a.stop:
                a.stop = b.start if b and b.start > a.start else a.start + 3600
    return out


def programmes(guide: dict[str, list[Programme]], ch: Channel) -> list[Programme]:
    """All that the guide has for this channel, in order."""
    return (guide.get(ch.tvg_id) if ch.tvg_id else None) or guide.get("_name:" + _norm(ch.name)) or []


def now_next(guide: dict[str, list[Programme]], ch: Channel, now: float | None = None):
    now = time.time() if now is None else now
    progs = programmes(guide, ch)
    cur = next((p for p in progs if p.start <= now < p.stop), None)
    nxt = next((p for p in progs if p.start >= (cur.stop if cur else now)), None)
    return cur, nxt


# ---------------------------------------------------------------------------- sources & cache
def cache_dir():
    d = paths.data_dir() / "iptv"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_name(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]


def _atomic_write(path, data: bytes) -> None:
    import tempfile
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _download_to(client, url: str, path, limit: int) -> None:
    """Stream a (possibly huge) file straight to disk – a 500 MB guide never sits in memory."""
    import shutil
    import tempfile
    if os.path.isfile(url):
        shutil.copyfile(url, path)
        return
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".part")
    try:
        n = 0
        with os.fdopen(fd, "wb") as f, client.stream("GET", url) as r:
            if r.status_code in (401, 403):
                raise IptvError(f"The server refused access ({r.status_code})")
            if r.status_code == 404:
                raise IptvError("Not found (404) – check the link")
            r.raise_for_status()
            for chunk in r.iter_bytes():
                n += len(chunk)
                if n > limit:
                    raise IptvError("The file is too big")
                f.write(chunk)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _fetch(client, url: str, limit: int) -> bytes:
    if os.path.isfile(url):
        if os.path.getsize(url) > limit:
            raise IptvError("The file is too big")
        with open(url, "rb") as f:
            return f.read()
    if url.lower().startswith("file://"):
        from urllib.request import url2pathname
        with open(url2pathname(urlsplit(url).path), "rb") as f:
            return f.read(limit)
    buf = bytearray()
    with client.stream("GET", url) as r:
        if r.status_code in (401, 403):
            raise IptvError(f"The server refused access ({r.status_code})")
        if r.status_code == 404:
            raise IptvError("Not found (404) – check the link")
        r.raise_for_status()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > limit:
                raise IptvError("The file is too big")
    return bytes(buf)


def _decode(data: bytes) -> str:
    if data[:2] == b"\x1f\x8b":
        # (at most MAX_PLAYLIST_BYTES unpacked: a tiny "gzip bomb" can't fill the memory – Phase 26)
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            data = gz.read(MAX_PLAYLIST_BYTES + 1)
        if len(data) > MAX_PLAYLIST_BYTES:
            raise IptvError("The playlist is too big")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def source_id(src: dict) -> str:
    return _cache_name(src.get("kind", "m3u"), src.get("url", ""), src.get("user", ""))


_PW = "{UDP-PASSWORD}"


def _hide_password(text: str, src: dict) -> str:
    """Phase 26: the Xtream password is part of every channel link; the cache on disk gets a placeholder instead
    (the real password stays only in settings.json, encrypted)."""
    pw = src.get("password") or ""
    return text.replace(quote(pw, safe=""), _PW) if src.get("kind") == "xtream" and pw else text


def _show_password(text: str, src: dict) -> str:
    return text.replace(_PW, quote(src.get("password") or "", safe="")) if _PW in text else text


def _read_cache(path, src: dict, name: str) -> tuple[list[Channel], str]:
    data = json.loads(_show_password(path.read_text(encoding="utf-8"), src))
    if data.get("info") and src.get("kind") == "xtream":
        INFO.setdefault((xtream_base(src["url"]), src.get("user", "")), data["info"])
    return [Channel(**{**c, "source": name}) for c in data["channels"]], src.get("epg") or data.get("epg", "")


def load_source(client, src: dict, force: bool = False) -> tuple[list[Channel], str]:
    """Channels of one source (from the cache if fresh enough) and its TV guide link."""
    name = src.get("name") or "IPTV"
    path = cache_dir() / f"{source_id(src)}.json"
    if not force and path.exists() and time.time() - path.stat().st_mtime < REFRESH_HOURS * 3600:
        try:
            return _read_cache(path, src, name)
        except (ValueError, KeyError, TypeError):
            pass
    try:
        if src.get("kind") == "xtream":
            chans = xtream_channels(client, src["url"], src.get("user", ""), src.get("password", ""), name)
            epg = xtream_epg(src["url"], src.get("user", ""), src.get("password", ""))
        else:
            chans, header = parse_m3u(_decode(_fetch(client, src["url"], MAX_PLAYLIST_BYTES)), name)
            epg = epg_link(header)
            if not chans:
                raise IptvError("No channels in this playlist (is it an M3U file?)")
    except Exception:
        if path.exists():                       # offline / server down: use the last good copy
            return _read_cache(path, src, name)
        raise
    _atomic_write(path, _hide_password(json.dumps({"channels": [asdict(c) for c in chans], "epg": epg,
                                                    "info": source_info(src)}),
                                       src).encode("utf-8"))
    return chans, src.get("epg") or epg


def load_guide(client, url: str, channels: list[Channel], force: bool = False) -> dict[str, list[Programme]]:
    """Download (cached) and read a TV guide for these channels."""
    if not url:
        return {}
    path = cache_dir() / f"epg_{_cache_name(url)}.xml"
    fresh = path.exists() and time.time() - path.stat().st_mtime < REFRESH_HOURS * 3600
    if force or not fresh:
        try:
            _download_to(client, url, path, MAX_EPG_BYTES)
        except Exception:
            if not path.exists():                # offline: the last guide is better than none
                raise
    ids = {c.tvg_id for c in channels if c.tvg_id}
    names = {_norm(c.name) for c in channels if not c.tvg_id}
    back = {c.tvg_id or "_name:" + _norm(c.name): min(EPG_DAYS_CATCHUP, c.catchup_days) * 86400 for c in channels if c.catchup}
    return parse_xmltv(str(path), ids, names, back=back)


def forget_source(src: dict) -> None:
    try:
        (cache_dir() / f"{source_id(src)}.json").unlink()
    except OSError:
        pass


def fmt_clock(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%H:%M")
