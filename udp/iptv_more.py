"""Phase 145b: more from a TV provider's login than its live channels – what was on before (catch-up), its films and series –
and free radio from all over the world (radio-browser.info, a public, community-kept list).

The provider's password is part of every link: links are made when something is played, the lists kept on disk have none."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

from . import iptv
from .iptv import Channel, IptvError, _number

DAY = 86400
KEEP = 24 * 3600                         # the lists of films and series are asked for again after a day
RADIO = ("https://de1.api.radio-browser.info", "https://fi1.api.radio-browser.info", "https://all.api.radio-browser.info")
AGENT = "Rangvo/1 (free desktop player)"
_LETTER = {"Y": "%Y", "m": "%m", "d": "%d", "H": "%H", "M": "%M", "S": "%S"}


# ---------------------------------------------------------------------------- catch-up
def can_catch_up(ch: Channel, prog, now: float | None = None) -> bool:
    """Is this programme (begun already) still kept by the provider?"""
    now = time.time() if now is None else now
    return bool(ch.catchup) and prog.start < now - 30 and prog.start > now - max(ch.catchup_days, 1 / 24) * DAY


def _stamp(t: float, form: str | None) -> str:
    if not form:
        return str(int(t))
    d = datetime.fromtimestamp(t, timezone.utc)
    return "".join(d.strftime(_LETTER[c]) if c in _LETTER else c for c in form)


def fill_in(text: str, start: float, stop: float, now: float) -> str:
    """The places in a catch-up link ({utc}, ${start}, {duration:60}, {Y}-{m}-{d} …) – as Kodi's IPTV Simple reads them."""
    long = max(1, int(stop - start))

    def put(m):
        name, _s, form = m.group(1).partition(":")
        if name in ("utc", "start"):
            return _stamp(start, form)
        if name in ("lutc", "now", "timestamp"):
            return _stamp(now, form)
        if name in ("utcend", "end"):
            return _stamp(stop, form)
        if name in ("duration", "offset"):
            n = long if name == "duration" else int(now - start)
            return str(max(1, n // max(1, int(form)))) if form.isdigit() else str(n)
        if name in _LETTER:
            return _stamp(start, name)
        return m.group(0)
    return re.sub(r"\$?\{([A-Za-z]+(?::[^}]*)?)\}", put, text)


def catchup_url(ch: Channel, start: float, stop: float, now: float | None = None) -> str:
    """The link that plays what was on from `start` to `stop`."""
    now = time.time() if now is None else now
    a, b = start + ch.catchup_shift, stop + ch.catchup_shift
    if ch.catchup == "xc":
        m = re.match(r"^(https?://[^/]+(?:/.*)?)/(?:live/)?([^/]+)/([^/]+)/(\d+)(?:\.\w+)?(?:\?.*)?$", ch.url)
        if not m:
            raise IptvError("This channel's link can't be used for catch-up")
        base = m.group(1)[:-5] if m.group(1).endswith("/live") else m.group(1)
        return f"{base}/timeshift/{m.group(2)}/{m.group(3)}/{max(1, round((stop - start) / 60))}/{_stamp(a, 'Y-m-d:H-M')}/{m.group(4)}.ts"
    if ch.catchup in ("default", "vod") and ch.catchup_source:
        src = ch.catchup_source
        if not re.match(r"^\w+://", src):                                # (only the end of a link: behind the channel's own)
            src = ch.url + src
        return fill_in(src, a, b, now)
    if ch.catchup in ("append", "default") and ch.catchup_source:
        return fill_in(ch.url + ch.catchup_source, a, b, now)
    if ch.catchup == "flussonic":
        m = re.match(r"^(https?://[^/]+)/(.*)/([^/]*)(mpegts|\.m3u8)(\?.+=.+)?$", ch.url)
        if m:
            host, chan, name, end, query = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5) or ""
            if end == "mpegts":
                return f"{host}/{chan}/timeshift_abs-{int(a)}.ts{query}"
            long = max(60, int(stop - start))
            return f"{host}/{chan}/{name or 'index'}-{int(a)}-{long}.m3u8{query}"
        raise IptvError("This channel's link can't be used for catch-up")
    return ch.url + ("&" if "?" in ch.url else "?") + f"utc={int(a)}&lutc={int(now)}"


# ---------------------------------------------------------------------------- films and series of an Xtream login
def _api(src: dict) -> str:
    return (f"{iptv.xtream_base(src['url'])}/player_api.php?username={quote(src.get('user', ''), safe='')}"
            f"&password={quote(src.get('password', ''), safe='')}")


def _ask(client, url: str):
    r = client.get(url)
    if r.status_code in (401, 403):
        raise IptvError("The provider refused the login")
    if r.status_code >= 400:
        raise IptvError(f"The provider's server answered with an error ({r.status_code})")
    try:
        return r.json()
    except ValueError:
        raise IptvError("The provider's server gave no list") from None


def film_url(src: dict, kind: str, num: str, ext: str) -> str:
    return (f"{iptv.xtream_base(src['url'])}/{'series' if kind == 'episode' else 'movie'}/{quote(src.get('user', ''), safe='')}/"
            f"{quote(src.get('password', ''), safe='')}/{num}.{re.sub(r'[^A-Za-z0-9]', '', ext or '') or 'mp4'}")


def _entry(src: dict, d: dict) -> Channel:
    c = Channel(name=d["n"], url="", group=d.get("g", ""), logo=d.get("i", ""), source=src.get("name", ""), kind=d["k"], num=d["id"])
    c.url = f"series:{d['id']}" if d["k"] == "series" else film_url(src, d["k"], d["id"], d.get("x", ""))
    return c


def films(client, src: dict, kind: str, force: bool = False) -> list[Channel]:
    """All "film"s or "series" of a login (kept for a day; offline: the last list)."""
    path = iptv.cache_dir() / f"{iptv.source_id(src)}_{kind}.json"

    def kept():
        return [_entry(src, d) for d in json.loads(path.read_text(encoding="utf-8"))]
    if not force and path.exists() and time.time() - path.stat().st_mtime < KEEP:
        try:
            return kept()
        except (ValueError, KeyError, TypeError):
            pass
    word = "series" if kind == "series" else "vod"
    try:
        cats = {str(c.get("category_id")): str(c.get("category_name") or "")
                for c in (_ask(client, f"{_api(src)}&action=get_{word}_categories") or []) if isinstance(c, dict)}
        got = _ask(client, f"{_api(src)}&action={'get_series' if kind == 'series' else 'get_vod_streams'}") or []
    except Exception:
        if path.exists():
            return kept()
        raise
    out = []
    for f in got if isinstance(got, list) else []:
        num = f.get("series_id") if kind == "series" else f.get("stream_id")
        if num is None:
            continue
        out.append({"k": kind, "id": str(num), "n": str(f.get("name") or num).strip(), "g": cats.get(str(f.get("category_id")), ""),
                    "i": str((f.get("cover") if kind == "series" else f.get("stream_icon")) or ""),
                    "x": str(f.get("container_extension") or "")})
    iptv._atomic_write(path, json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return [_entry(src, d) for d in out]


def episodes(client, src: dict, series: Channel) -> list[Channel]:
    """The episodes of a series, in order."""
    got = _ask(client, f"{_api(src)}&action=get_series_info&series_id={quote(series.num, safe='')}")
    seasons = (got or {}).get("episodes") if isinstance(got, dict) else None
    lists = seasons.values() if isinstance(seasons, dict) else seasons if isinstance(seasons, list) else []
    out = []
    for eps in lists:
        for e in eps if isinstance(eps, list) else []:
            if not isinstance(e, dict) or e.get("id") is None:
                continue
            season, n = int(_number(e.get("season"))), int(_number(e.get("episode_num")))
            title = str(e.get("title") or "").strip()
            info = e.get("info") if isinstance(e.get("info"), dict) else {}
            name = title if series.name.casefold() in title.casefold() else f"{series.name} S{season:02d}E{n:02d}" + \
                (f" – {title}" if title else "")
            out.append(((season, n), Channel(name=name, url=film_url(src, "episode", str(e["id"]), str(e.get("container_extension") or "")),
                                             group=f"Season {season}", logo=str(info.get("movie_image") or series.logo),
                                             source=series.source, kind="episode", num=str(e["id"]))))
    out.sort(key=lambda x: x[0])
    return [c for _k, c in out]


def memory_key(c: Channel) -> str:
    """How the Player remembers a provider's film (its link has the password in it)."""
    ext = re.search(r"\.(\w+)$", c.url)
    return f"rangvo-tv://{quote(c.source, safe='')}/{c.kind}/{c.num}.{ext.group(1) if ext else 'mp4'}"


# ---------------------------------------------------------------------------- radio
def _radio(client, path: str):
    last = None
    for host in RADIO:
        try:
            r = client.get(host + path, headers={"User-Agent": AGENT}, timeout=12)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001 – (the next server)
            last = e
    raise IptvError(f"The radio list can't be reached: {type(last).__name__}")


def radio_countries(client) -> list[tuple[str, str]]:
    """[(country's name, its code)], those with the most stations first."""
    got = _radio(client, "/json/countries?order=stationcount&reverse=true&hidebroken=true")
    return [(str(c.get("name") or c["iso_3166_1"]), str(c["iso_3166_1"])) for c in got if c.get("iso_3166_1")]


def radio(client, words: str = "", country: str = "", language: str = "", most: int = 300) -> list[Channel]:
    """Stations that were on the air when last looked at, the most heard first."""
    q = f"hidebroken=true&order=clickcount&reverse=true&limit={most}"
    for k, v in (("name", words), ("countrycode", country), ("language", language)):
        if v:
            q += f"&{k}={quote(v, safe='')}"
    out, seen = [], set()
    for s in _radio(client, f"/json/stations/search?{q}"):
        url = str(s.get("url_resolved") or s.get("url") or "")
        name = re.sub(r"\s+", " ", str(s.get("name") or "")).strip()
        if not name or url in seen or not url.lower().startswith(("http://", "https://")):
            continue
        seen.add(url)
        more = " · ".join(x for x in (str(s.get("country") or ""), str(s.get("language") or "").title()[:40],
                                      f"{s['bitrate']} kbps" if s.get("bitrate") else "") if x)
        out.append(Channel(name=name, url=url, group=more, logo=str(s.get("favicon") or ""), source="Radio", kind="radio",
                           num=str(s.get("stationuuid") or "")))
    return out


def radio_kept() -> list[Channel]:
    """Stations played or marked as favourites (the list itself is not on this PC)."""
    try:
        return [Channel(**d) for d in json.loads((iptv.cache_dir() / "radio.json").read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


def keep_radio(c: Channel) -> None:
    from dataclasses import asdict
    got = [c] + [x for x in radio_kept() if x.key != c.key]
    iptv._atomic_write(iptv.cache_dir() / "radio.json", json.dumps([asdict(x) for x in got[:300]], ensure_ascii=False).encode("utf-8"))
