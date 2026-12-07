"""BitTorrent downloads through libtorrent (the engine inside qBittorrent/Deluge).

Accepts magnet links, http(s) links to .torrent files (fetched with your cookies), and local
.torrent files (file:///...). DHT, peer exchange, local discovery and UPnP/NAT-PMP are on.
Pause keeps the data; resume re-checks what is already on disk and continues. After the
download it can keep seeding until a share ratio (Settings → Torrents), default: stop.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from .. import __version__, paths
from ..config import Settings
from ..models import DownloadItem
from ..utils import sanitize_filename
from .http_engine import DownloadError, DownloadStopped, build_client
from .ratelimit import TokenBucket

log = logging.getLogger(__name__)


def _lt():
    try:
        import libtorrent as lt
        return lt
    except Exception as e:  # noqa: BLE001
        raise DownloadError("Torrent support needs the 'libtorrent' package (Python 3.11–3.13). "
                            "Run setup.bat again.") from e


DHT_ROUTERS = ("dht.libtorrent.org:25401,router.bittorrent.com:6881,router.utorrent.com:6881,"
               "dht.transmissionbt.com:6881,dht.aelitis.com:6881")


def available() -> bool:
    try:
        _lt()
        return True
    except DownloadError:
        return False


def is_torrent_link(url: str) -> bool:
    low = (url or "").lower()
    if low.startswith("magnet:?"):
        return True
    path = urlparse(url).path.lower() if "://" in low else low
    return path.endswith(".torrent")


def proxy_settings(proxy: str, lt=None) -> dict:
    """Phase 26: torrents go through the proxy set in Settings → Connection too (before, only web downloads did, so
    peers saw your real address). Router port opening (UPnP / NAT-PMP) and local peer discovery are switched off
    then – they would announce this PC directly. socks5 is best (it carries peer and tracker traffic); an http proxy
    carries tracker and peer connections that it allows."""
    if not proxy:
        return {}
    u = urlparse(proxy if "://" in proxy else "http://" + proxy)
    scheme = (u.scheme or "").lower()
    auth = bool(u.username)
    kinds = {"socks5": 3 if auth else 2, "socks5h": 3 if auth else 2, "socks4": 1, "http": 5 if auth else 4,
             "https": 5 if auth else 4}
    if scheme not in kinds or not u.hostname:
        return {}
    kind = kinds[scheme]
    if lt is not None and hasattr(lt, "proxy_type_t"):
        names = {1: "socks4", 2: "socks5", 3: "socks5_pw", 4: "http", 5: "http_pw"}
        kind = int(getattr(lt.proxy_type_t, names[kind], kind))
    out = {"proxy_type": kind, "proxy_hostname": u.hostname,
           "proxy_port": u.port or (1080 if scheme.startswith("socks") else 8080),
           "proxy_peer_connections": True, "proxy_tracker_connections": True, "proxy_hostnames": True,
           "enable_upnp": False, "enable_natpmp": False, "enable_lsd": False}
    if auth:
        out["proxy_username"] = unquote(u.username or "")
        out["proxy_password"] = unquote(u.password or "")
    return out


class TorrentSession:
    """One libtorrent session for the whole app (like a torrent client)."""

    _instance: "TorrentSession | None" = None
    _lock = threading.Lock()

    def __init__(self, settings: Settings):
        lt = _lt()
        self.lt = lt
        self.settings = settings
        port = int(getattr(settings, "torrent_port", 0) or 0)
        pack = {
            "user_agent": f"Rangvo/{__version__} libtorrent/{lt.__version__}",
            "listen_interfaces": f"0.0.0.0:{port},[::]:{port}",
            "enable_dht": True, "enable_lsd": True, "enable_upnp": True, "enable_natpmp": True,
            # Phase 62: the usual DHT entry points – libtorrent knows only its own; a magnet link without trackers
            # (or a bare info hash) is found through the DHT alone, so one unreachable entry point meant nothing
            "dht_bootstrap_nodes": DHT_ROUTERS,
            "alert_mask": lt.alert_category.error | lt.alert_category.status | lt.alert_category.storage,
            "announce_to_all_trackers": True, "announce_to_all_tiers": True,
            # Phase 51: a torrent waiting for your choice of files wants nothing yet – keep its connections to
            # complete copies (seeds) instead of closing them, so it can start the moment you choose
            "close_redundant_connections": False,
        }
        pack.update(proxy_settings(getattr(settings, "proxy", ""), lt))
        if getattr(settings, "_torrent_test_mode", False):   # local tests: allow 127.0.0.1 peers/seeds
            pack.update({"enable_dht": False, "enable_lsd": False, "enable_upnp": False,
                         "enable_natpmp": False, "allow_multiple_connections_per_ip": True,
                         "ssrf_mitigation": False, "listen_interfaces": "127.0.0.1:0"})
        self.ses = lt.session(pack)
        if getattr(settings, "_torrent_test_mode", False):
            # local peers normally ignore speed limits; tests need them limited
            f = lt.ip_filter()
            f.add_rule("0.0.0.0", "255.255.255.255", 1 << lt.session.global_peer_class_id)
            self.ses.set_peer_class_filter(f)
        self.seeding: list[tuple[object, float]] = []      # (handle, target ratio)
        self._mx = threading.Lock()
        self._alerts_mx = threading.Lock()
        self._flushed: list = []                           # handles whose "written to disk" came in (all torrents)
        self.apply_limits()
        threading.Thread(target=self._seed_watch, daemon=True, name="udp-seed").start()

    @classmethod
    def get(cls, settings: Settings) -> "TorrentSession":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(settings)
            return cls._instance

    @classmethod
    def reset(cls) -> None:          # tests
        with cls._lock:
            cls._instance = None

    def apply_limits(self, download_bps: int | None = None) -> None:
        s = self.settings
        dl = download_bps if download_bps is not None else s.speed_limit_kbps * 1024
        ul = int(getattr(s, "torrent_upload_limit_kbps", 0) or 0) * 1024
        self.ses.apply_settings({"download_rate_limit": int(dl), "upload_rate_limit": ul})

    def wait_flushed(self, handle, timeout: float = 20.0) -> bool:
        """Ask libtorrent to write everything still held in memory to disk, and wait until it has.
        "Completed" must mean the whole file is on disk (checksums, auto-extract and the Player read it)."""
        lt = self.lt
        try:
            handle.flush_cache()
        except Exception:  # noqa: BLE001
            return False
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._alerts_mx:
                # Phase 109.4: an alert object is valid only until the next pop_alerts() – libtorrent reuses its
                # memory. The old code kept the alerts in a list across pops and read `.handle` of an old one:
                # with the owner's libtorrent that raised Boost.Python.ArgumentError (the memory held another kind
                # of alert by then), so a torrent finished a second time ("more files later") ended as FAILED –
                # it could also crash. Now only the handle (a plain copy) is kept, read at once.
                for a in self.ses.pop_alerts():
                    if isinstance(a, lt.cache_flushed_alert):
                        try:
                            self._flushed.append(a.handle)
                        except Exception:  # noqa: BLE001 – can't tell whose: counts for everyone waiting
                            self._flushed.append(None)
                self._flushed = self._flushed[-200:]
                for i, h in enumerate(self._flushed):
                    try:
                        mine = h is None or h == handle
                    except Exception:  # noqa: BLE001
                        mine = False
                    if mine:
                        del self._flushed[i]
                        return True
            time.sleep(0.05)
        log.info("disk flush not confirmed within %.0f s", timeout)
        return False

    def keep_seeding(self, handle, ratio: float) -> None:
        with self._mx:
            self.seeding.append((handle, ratio))

    def remove(self, handle, delete_files: bool = False) -> None:
        with self._mx:
            self.seeding = [(h, r) for h, r in self.seeding if h != handle]
        try:
            if delete_files:
                self.ses.remove_torrent(handle, self.lt.session.delete_files)
            else:
                self.ses.remove_torrent(handle)
        except Exception:  # noqa: BLE001
            log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)

    def _seed_watch(self) -> None:
        while True:
            time.sleep(5)
            with self._mx:
                items = list(self.seeding)
            for h, target in items:
                try:
                    st = h.status()
                    wanted = max(1, st.total_wanted)
                    if st.all_time_upload / wanted >= target:
                        log.info("seed ratio reached for %s", st.name)
                        self.remove(h)
                except Exception:  # noqa: BLE001
                    self.remove(h)


HOLD_FILES = 100_000        # Phase 51: "fetch nothing yet" for up to this many files (a torrent's file list)


class TorrentDownloader:
    METADATA_TIMEOUT = 300          # s without metadata and without any peer -> give up

    def __init__(self, item: DownloadItem, settings: Settings,
                 global_limiter: TokenBucket | None = None,
                 stop_event: threading.Event | None = None):
        self.item = item
        self.settings = settings
        self.global_limiter = global_limiter or TokenBucket(0)
        self.stop_event = stop_event or threading.Event()
        self.lock = threading.Lock()
        self.handle = None

    def snapshot_segments(self) -> list[dict]:
        return []

    # --------------------------------------------------------------- inputs
    def _cache_file(self) -> str:
        folder = paths.data_dir() / "torrents"
        folder.mkdir(exist_ok=True)
        return str(folder / f"{self.item.id}.torrent")

    def _params(self):
        lt = _lt()
        url = self.item.url.strip()
        cached = self._cache_file()
        if os.path.exists(cached):                       # metadata saved earlier (resume)
            atp = lt.add_torrent_params()
            atp.ti = lt.torrent_info(cached)
            if url.startswith("magnet:"):
                mag = lt.parse_magnet_uri(url)
                atp.trackers = list(mag.trackers)      # keep everything the link knew about
                atp.peers = list(mag.peers)
                atp.url_seeds = list(mag.url_seeds)
            return atp
        if url.startswith("magnet:"):
            try:
                return lt.parse_magnet_uri(url)
            except Exception as e:  # noqa: BLE001
                raise DownloadError(f"Invalid magnet link: {e}") from e
        if url.lower().startswith("file:"):
            path = url2pathname(unquote(urlparse(url).path))
            if os.name == "nt" and path.startswith("\\") and ":" in path[:4]:
                path = path.lstrip("\\")
            data = open(path, "rb").read()
        elif os.path.exists(url):
            data = open(url, "rb").read()
        else:
            client = build_client(self.settings, self.item)
            try:
                r = client.get(url)
                if r.status_code >= 400:
                    raise DownloadError(f"Could not fetch the .torrent file (HTTP {r.status_code})")
                data = r.content
            finally:
                client.close()
        try:
            info = lt.bdecode(data)
            if not info or b"info" not in info:
                raise ValueError("no info dictionary")
            ti = lt.torrent_info(info)
        except Exception:  # noqa: BLE001
            raise DownloadError("That link did not return a valid .torrent file (it may need a login, "
                                "or the site sent a web page instead)") from None
        atp = lt.add_torrent_params()
        atp.ti = ti
        return atp

    # ------------------------------------------------------------------ run
    def run(self) -> str:
        _lt()                                            # (a clear error when libtorrent is missing)
        item, s = self.item, self.settings
        ses = TorrentSession.get(s)
        if not item.save_dir:
            base = s.download_dir
            if s.use_categories:
                base = os.path.join(base, "Torrents")
            item.save_dir = base
        os.makedirs(item.save_dir, exist_ok=True)
        atp = self._params()
        atp.save_path = item.save_dir
        # Phase 51: nothing is fetched before your choice – the priorities go in with the torrent itself (for a
        # magnet link libtorrent keeps them until the file list arrives, then starts on the chosen files only)
        hold = item.choose_files and not self._wanted(item)
        if hold or self._wanted(item):
            want = self._wanted(item)
            try:
                atp.file_priorities = [0] * HOLD_FILES if hold else [4 if w else 0 for w in want]
            except Exception as e:  # noqa: BLE001
                log.info("file priorities not accepted with the torrent: %s", e)
        try:
            h = ses.ses.add_torrent(atp)
        except Exception as e:  # noqa: BLE001
            raise DownloadError(f"Could not start the torrent: {e}") from e
        self.handle = h
        if item.speed_limit_kbps:
            h.set_download_limit(item.speed_limit_kbps * 1024)
        start = time.monotonic()
        saved_meta = os.path.exists(self._cache_file())
        streaming = False
        applied = "unset"                                  # Phase 51: the file choice last given to libtorrent
        settled = 0.0                                      # (a moment after a change before "finished" counts)
        try:
            while True:
                if self.stop_event.is_set():
                    raise DownloadStopped()
                ses.apply_limits(int(self.global_limiter.rate))
                st = h.status()
                if st.errc.value():
                    raise DownloadError(f"Torrent error: {st.errc.message()}")
                if st.has_metadata:
                    if not saved_meta:
                        self._save_metadata(h)
                        saved_meta = True
                    item.filename = sanitize_filename(st.name) if st.name else item.filename
                    # Phase 51: which files – the list once, then your choice (asked when there are several)
                    if not item.torrent_files:
                        item.torrent_files = self._file_list(h)
                    n = len(item.torrent_files)
                    real = sum(1 for f in item.torrent_files if not f.get("pad"))
                    if item.choose_files and real > 1 and not self._wanted(item):
                        if applied != "hold":
                            self._prioritize(h, [0] * n)          # nothing is fetched while you choose
                            applied, item.files_pending = "hold", True
                            item.preview_path = ""
                        item.note = "Choose the files to download (right-click → Choose files…)"
                        item.size = sum(f.get("size", 0) for f in item.torrent_files)
                        item.downloaded = 0
                        time.sleep(0.5)
                        continue
                    item.files_pending = False
                    wanted = self._wanted(item)
                    if wanted != applied:
                        self._prioritize(h, [4 if w else 0 for w in wanted] if wanted else [4] * n)
                        if applied != "unset":                # a new choice: look for sources again now
                            self._find_peers(h)
                        applied, settled = wanted, time.monotonic() + 1.5
                        item.preview_path = ""
                    if not item.preview_path:
                        item.preview_path = self._largest_media(h, item.save_dir, wanted)
                    if item.stream != streaming:
                        streaming = item.stream
                        self._set_sequential(h, streaming)
                    item.size = st.total_wanted
                    item.downloaded = st.total_wanted_done
                    state = str(st.state).split(".")[-1]
                    if state.startswith("checking"):
                        item.note = f"Checking files… {st.progress * 100:.0f}%"
                    else:
                        item.note = f"{st.num_peers} peers · {st.num_seeds} seeds"
                    if wanted and sum(wanted) < real:
                        item.note += f" · {sum(wanted)} of {real} files"
                    if time.monotonic() >= settled and (st.is_finished or st.is_seeding or (
                            st.total_wanted and st.total_wanted_done >= st.total_wanted
                            and not state.startswith("checking"))):
                        break
                else:
                    item.note = f"Fetching metadata… ({st.num_peers} peers)"
                    if st.num_peers == 0 and time.monotonic() - start > self.METADATA_TIMEOUT:
                        link = item.url.strip()
                        bare = link.startswith("magnet:") and "tr=" not in link
                        raise DownloadError(
                            "No one sharing this torrent was found in 5 minutes" +
                            (" – a bare info hash (or a magnet link without trackers) is looked up on the DHT "
                             "network only; the full magnet link or the .torrent file, with its trackers, often "
                             "works when this doesn't" if bare else " (dead torrent, or your network blocks "
                             "BitTorrent)") + ". Retry to look again.")
                time.sleep(0.5)
        except DownloadStopped:
            ses.remove(h, delete_files=False)       # manager deletes data if the item is removed
            raise
        except BaseException:
            ses.remove(h, delete_files=False)
            raise
        path = os.path.join(item.save_dir, h.status().name or item.filename)
        wanted = self._wanted(item)
        if wanted and sum(wanted) == 1 and sum(1 for f in item.torrent_files if not f.get("pad")) > 1:
            # one file chosen: that file is "it"
            rel = item.torrent_files[wanted.index(True)]["path"]
            path = os.path.join(item.save_dir, rel)
            item.filename = rel
        item.note = "Writing to disk…"
        ses.wait_flushed(h)
        ratio = float(getattr(s, "torrent_seed_ratio", 0) or 0)
        if ratio > 0:
            ses.keep_seeding(h, ratio)
            item.note = f"Seeding to ratio {ratio:g}"
        else:
            ses.remove(h)
            item.note = ""
        item.size = item.downloaded = item.size or item.downloaded
        return path

    @staticmethod
    def _file_list(h) -> list[dict]:
        """Phase 51: the files inside the torrent – [{"path", "size"}] (paths as the torrent names them)."""
        try:
            fs = h.torrent_file().files()
            pad = getattr(getattr(_lt(), "file_storage", None), "flag_pad_file", 1)
            out = []
            for i in range(fs.num_files()):
                f = {"path": fs.file_path(i), "size": int(fs.file_size(i))}
                try:
                    if fs.file_flags(i) & pad:            # padding between files (BitTorrent v2): not content
                        f["pad"] = True
                except Exception:  # noqa: BLE001
                    pass
                out.append(f)
            return out
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _wanted(item) -> tuple | None:
        """Your choice as a tuple of bools, or None for "every file" (also when it doesn't fit this torrent)."""
        w = list(item.file_wanted or [])
        files = item.torrent_files or []
        if not w or len(w) != len(files) or not any(w):
            return None
        return tuple(bool(x) and not f.get("pad") for x, f in zip(w, files))     # (padding is never fetched)

    def _find_peers(self, h) -> None:
        """Ask the trackers and the DHT for peers straight away and reconnect the peers a magnet link names (x.pe) –
        after a wait for your choice, a torrent may have been left without any connection."""
        for fn in ("force_reannounce", "force_dht_announce"):
            try:
                getattr(h, fn)()
            except Exception:  # noqa: BLE001
                pass
        url = self.item.url.strip()
        if url.startswith("magnet:"):
            from urllib.parse import parse_qs
            for pe in parse_qs(urlparse(url).query).get("x.pe", []):
                host, _, port = pe.rpartition(":")
                try:
                    h.connect_peer((host.strip("[]"), int(port)))
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _prioritize(h, prios: list[int]) -> None:
        try:
            h.prioritize_files(prios)
        except Exception as e:  # noqa: BLE001
            log.info("could not set file priorities: %s", e)

    @staticmethod
    def _largest_media(h, save_dir: str, wanted: tuple | None = None) -> str:
        """Path of the biggest video/audio file in the torrent (what "Play while downloading" opens) – of the files
        you chose (Phase 51)."""
        from ..utils import CATEGORIES
        media = CATEGORIES["Video"] | CATEGORIES["Music"]
        try:
            fs = h.torrent_file().files()
            best, size = "", -1
            for i in range(fs.num_files()):
                if wanted and not wanted[i]:
                    continue
                p = fs.file_path(i)
                if os.path.splitext(p)[1].lower() in media and fs.file_size(i) > size:
                    best, size = p, fs.file_size(i)
            return os.path.join(save_dir, best) if best else ""
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _set_sequential(h, on: bool) -> None:
        """Download pieces in order so the start of the video is playable early."""
        lt = _lt()
        flag = lt.torrent_flags.sequential_download
        try:
            if on:
                h.set_flags(flag)
            else:
                h.unset_flags(flag)
        except Exception as e:  # noqa: BLE001
            log.info("sequential download not available: %s", e)

    def _save_metadata(self, h) -> None:
        lt = _lt()
        try:
            ti = h.torrent_file()
            if ti is None:
                return
            data = lt.bencode(lt.create_torrent(ti).generate())
            with open(self._cache_file(), "wb") as f:
                f.write(data)
        except Exception as e:  # noqa: BLE001
            log.info("could not cache torrent metadata: %s", e)


def forget(item: DownloadItem) -> None:
    """Drop cached metadata when a torrent item is removed."""
    try:
        os.remove(str(paths.data_dir() / "torrents" / f"{item.id}.torrent"))
    except OSError:
        pass
