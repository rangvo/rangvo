"""Logins from the browser for links added in the app (Phase 24, point 3.1).

The browser extension keeps one native-messaging connection open (`runtime.connectNative`) while the app runs. Its
host process attaches to the app over the private channel (udp/ipc.py, {"cmd": "attach"}), so the app can ask the
browser for the cookies of ONE link when a download starts that has none – e.g. a link pasted into the app or
taken from the Link Grabber. The extension answers with the cookies the browser itself would send to that
address (`cookies.getAll({url})`), nothing else.

Privacy: the cookies are kept in memory only – never in udp.db or the settings – for a few minutes per site, and
only sent to that same link. Switch off: Settings → Browser → "Use my browser's logins for links added in the app".
"""
from __future__ import annotations

import itertools
import json
import logging
import threading
import time
from urllib.parse import urlsplit

log = logging.getLogger(__name__)
CACHE_SECONDS = 300
ASK_TIMEOUT = 4.0
PAGE_TIMEOUT = 45.0      # Phase 104: the browser opens and reads a whole page


def _let_come_to_front() -> None:
    """Windows lets another program's window come forward only when the one in front allows it."""
    import sys
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except (AttributeError, OSError):
            log.debug("ignored error", exc_info=True)


class BrowserLinks:
    def __init__(self):
        self._links: list[dict] = []          # {"conn", "lock", "browser"}
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._cache: dict[str, tuple[float, str, str]] = {}   # site -> (time, cookies, user agent)

    # ------------------------------------------------------------ connections
    def attach(self, conn, msg: dict) -> None:
        """Called by the private channel for a host that stays connected."""
        browser = str(msg.get("browser") or "browser")[:40]
        with self._lock:
            self._links.append({"conn": conn, "lock": threading.Lock(), "browser": browser})
        log.info("browser link: %s connected", browser)

    def browsers(self) -> list[str]:
        with self._lock:
            return [lk["browser"] for lk in self._links]

    def _drop(self, link: dict) -> None:
        with self._lock:
            if link in self._links:
                self._links.remove(link)
        try:
            link["conn"].close()
        except Exception:  # noqa: BLE001
            log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)

    def close(self) -> None:
        for link in list(self._links):
            self._drop(link)

    def ask(self, msg: dict, timeout: float = ASK_TIMEOUT, first_only: bool = False) -> list[dict]:
        """Send one request to every connected browser; their answers (browsers that don't answer are skipped).
        `first_only`: stop at the first browser that answers (Phase 104: a page is read by one browser)."""
        answers = []
        for link in list(self._links):
            if first_only and answers:
                break
            req = {**msg, "id": next(self._ids)}
            try:
                with link["lock"]:
                    link["conn"].send_bytes(json.dumps(req).encode("utf-8"))
                    end = time.monotonic() + timeout
                    while True:                                # (skip a late answer to an older request)
                        left = end - time.monotonic()
                        if left <= 0 or not link["conn"].poll(left):
                            break
                        reply = json.loads(link["conn"].recv_bytes(1_000_000).decode("utf-8"))
                        if isinstance(reply, dict) and reply.get("id") == req["id"]:
                            answers.append(reply)
                            break
            except (EOFError, OSError, ValueError) as e:
                log.info("browser link: %s left (%s)", link["browser"], e.__class__.__name__)
                self._drop(link)
        return answers

    # ---------------------------------------------------------------- pages (Phase 104)
    def read_page(self, url: str, timeout: float = PAGE_TIMEOUT) -> dict | None:
        """The Link Grabber's "Grab through my browser": the browser opens the page in a background tab, collects
        its links as it shows them (pages built by scripts, pages behind your login) and closes the tab again.
        {"links", "url", "title", "cookies"} – or None when no browser is linked / it couldn't."""
        if not url.lower().startswith(("http://", "https://")) or not self._links:
            return None
        for a in self.ask({"cmd": "page", "url": url}, timeout=timeout, first_only=True):
            if isinstance(a.get("links"), list):
                return {"links": [str(x) for x in a["links"][:5000] if isinstance(x, str)],
                        "url": str(a.get("url") or url)[:8000], "title": str(a.get("title") or "")[:300],
                        "cookies": str(a.get("cookies") or "")[:20000]}
        return None

    # ---------------------------------------------------------------- "Take exactly this" (Phase 142)
    def pick(self, url: str = "", token: str = "") -> str:
        """The page comes to the front in the browser, ready to point at one file or video. `url` "": the tab the person
        looked at last. `token` comes back with what he takes. "" when it worked, else what to do, in plain words."""
        if not self._links:
            return "No browser with the Rangvo extension is open. Open your browser and try again."
        _let_come_to_front()
        got = self.ask({"cmd": "pick", "url": url, "token": token}, first_only=True)
        if any(a.get("ok") for a in got):
            return ""
        if any(a.get("error") == "no page" for a in got):
            return "Paste the page's address first, or open the page in your browser."
        return ("Your browser's Rangvo extension is an older one. Reload it once on the browser's extensions page "
                "(version 1.8 is needed), then try again.")

    # ---------------------------------------------------------------- streams (Phase 134)
    def streams_for(self, url: str) -> list[dict]:
        """The video streams the browser's player loaded on this page, if it is open in a tab right now."""
        if not url.lower().startswith(("http://", "https://")) or not self._links:
            return []
        from . import streams
        for a in self.ask({"cmd": "streams", "url": url}):
            ua = str(a.get("user_agent") or "")
            got = streams.clean([{**s, "user_agent": ua} for s in a.get("streams") or [] if isinstance(s, dict)])
            if got:
                return got
        return []

    # ---------------------------------------------------------------- cookies
    @staticmethod
    def _site(url: str) -> str:
        try:
            p = urlsplit(url)
            return f"{p.scheme}://{(p.hostname or '').lower()}:{p.port or ''}{p.path.rsplit('/', 1)[0]}"
        except ValueError:
            return ""

    def cookies_for(self, url: str) -> tuple[str, str]:
        """(cookies, browser user agent) the browser would send to this link; ("", "") if none / not linked."""
        if not url.lower().startswith(("http://", "https://")) or not self._links:
            return "", ""
        site = self._site(url)
        hit = self._cache.get(site)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1], hit[2]
        cookies, ua = "", ""
        for a in self.ask({"cmd": "cookies", "url": url}):
            c = a.get("cookies")
            if isinstance(c, str) and c:
                cookies, ua = c[:20000], str(a.get("user_agent") or "")[:1000]
                break
        self._cache[site] = (time.monotonic(), cookies, ua)
        if len(self._cache) > 200:
            self._cache.pop(next(iter(self._cache)))
        return cookies, ua
