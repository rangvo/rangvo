"""31 Dec 2026 – "Update Rangvo": a new version of the app itself, fetched, checked and changed over by one button.

How the others do it (looked up first): Chrome, VS Code and Velopack fetch only what changed, check it, put it beside the running
version, change over at a restart and go back when the new one doesn't start. The same here, with nothing extra to publish:

1. `check()` reads the list of releases on GitHub (the list, because "latest" leaves out previews) and the release's own small
   update file `rangvo-update.json`. It counts only with the right Ed25519 signature – the same key as the Find Files list.
2. `prepare()` reads the signed list of all files of the new version. A file this copy has already (same SHA-256) is copied; the
   others are read out of the release's one big zip, only those parts of it – so an update is as small as what changed, whatever
   version you come from. Every file is checked against the signed list. All of it lies in `_update\\new`, beside the old one.
3. `change_over()` writes `_update\\finish_update.bat` – plain commands, to be read by anyone – and starts it in a window you see.
   It waits till Rangvo has closed, moves the old files to `_update\\old` and the new ones in, and starts Rangvo.
4. The new Rangvo writes `_update\\started.txt` when its window is up. If that doesn't come, the same file puts the old version back.

Settings, library and downloads lie elsewhere (%APPDATA%) and are never touched, nor is anything in the program's folder that isn't
the program's. Nothing here runs by itself: only when you press the button."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from . import HOME_PAGE, __version__

log = logging.getLogger(__name__)

RELEASES = "https://api.github.com/repos/rangvo/rangvo/releases?per_page=20"
HOSTS = ("github.com", "api.github.com", ".githubusercontent.com")          # (where GitHub keeps the files of a release)
MANIFEST, SIGNATURE = "rangvo-update.json", "rangvo-update.json.sig"
LIST = "files.json"                       # the list of a version's own files, in its folder
WORK = "_update"
NEAR = 256 * 1024                         # (two parts of the zip as close as this are read in one go)
SPARE = 300 * 1024 * 1024                 # left free on the disk
ASCII_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]*$|^_internal$")


class UpdateError(Exception):
    """What went wrong, in words for the user."""


class Stopped(Exception):
    pass


@dataclass
class Update:
    version: str
    release: str
    notes: str
    date: str
    page: str
    size: int                                                   # of the whole new version, unpacked
    zip: dict = field(default_factory=dict)                     # {"name", "size", "sha256", "url"}
    files: dict = field(default_factory=dict)
    prefix: str = "Rangvo/"


# ------------------------------------------------------------------ this copy
def root() -> Path:
    return Path(sys.executable).resolve().parent


def kind(folder: Path | None = None) -> str:
    """"source" (run from the code), "installed" (by the Setup program) or "portable" (the unpacked folder)."""
    if folder is None and not getattr(sys, "frozen", False):
        return "source"
    folder = folder or root()
    return "installed" if any(folder.glob("unins*.exe")) else "portable"


def number(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4]) or (0,)


# ------------------------------------------------------------------ the net
def _allowed(url: httpx.URL) -> bool:
    return url.scheme == "https" and any(url.host == h or h.startswith(".") and url.host.endswith(h) for h in HOSTS)


def _client(proxy: str = "") -> httpx.Client:
    def look(req: httpx.Request) -> None:                        # (every hop)
        if not _allowed(req.url):
            raise UpdateError(f"The download was sent to another address ({req.url.host}) – stopped.")
    return httpx.Client(follow_redirects=True, max_redirects=5, timeout=httpx.Timeout(30.0), proxy=proxy or None,
                        event_hooks={"request": [look]}, headers={"User-Agent": f"Rangvo/{__version__}", "Accept-Encoding": "identity"})


def _small(c: httpx.Client, url: str, limit: int) -> bytes:
    out = bytearray()
    with c.stream("GET", url) as r:
        if r.status_code in (403, 429):
            raise UpdateError("GitHub is busy for this internet address right now – try again in an hour.")
        if r.status_code >= 400:
            raise UpdateError(f"GitHub answered {r.status_code}.")
        for part in r.iter_bytes():
            out += part
            if len(out) > limit:
                raise UpdateError("The answer is much too big – not used.")
    return bytes(out)


def _words(e: Exception) -> UpdateError:
    if isinstance(e, UpdateError):
        return e
    if isinstance(e, httpx.HTTPError):
        return UpdateError("No connection to GitHub. Check the internet and try again – nothing was changed.")
    return UpdateError(f"{e.__class__.__name__}: {e}")


def _verify(data: bytes, sig: bytes, key: str = "") -> dict:
    from Cryptodome.Signature import eddsa

    from .finder import CATALOG_KEY
    try:
        eddsa.new(eddsa.import_public_key(base64.b64decode(key or CATALOG_KEY)), "rfc8032").verify(data, base64.b64decode(sig.strip()))
        got = json.loads(data.decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        raise UpdateError("The signature of the new version doesn't match Rangvo's key – it was not used.") from None
    if not isinstance(got, dict) or got.get("what") != "rangvo-update" or got.get("v") != 1:
        raise UpdateError("The update file has a form this version doesn't know. Download the new version by hand once.")
    return got


def check(proxy: str = "", mine: str = "") -> Update | None:
    """The newest release with a signed update file that is newer than this copy, or None."""
    try:
        with _client(proxy) as c:
            rels = json.loads(_small(c, RELEASES, 8_000_000).decode("utf-8"))
            best = None
            for rel in rels if isinstance(rels, list) else []:
                have = {a.get("name"): a.get("browser_download_url") for a in rel.get("assets") or [] if isinstance(a, dict)}
                if rel.get("draft") or MANIFEST not in have or SIGNATURE not in have:
                    continue
                m = _verify(_small(c, have[MANIFEST], 1_000_000), _small(c, have[SIGNATURE], 1000))
                if best is None or number(m["version"]) > number(best[0]["version"]):
                    best = m, rel, have
                break                                            # (the list is newest first)
    except Exception as e:
        raise _words(e) from e
    if best is None or number(best[0]["version"]) <= number(mine or __version__):
        return None
    m, rel, have = best
    z, f = dict(m["zip"]), dict(m["files"])
    if z["name"] not in have or f["name"] not in have:
        raise UpdateError("The new version isn't complete on GitHub yet – try again later.")
    z["url"], f["url"] = have[z["name"]], have[f["name"]]
    return Update(m["version"], str(m.get("release", "")), str(m.get("notes", "")), str(m.get("date", "")),
                  str(rel.get("html_url") or HOME_PAGE + "/releases"), int(f["bytes"]), z, f, str(m.get("prefix", "Rangvo/")))


# ------------------------------------------------------------------ the parts of the zip that are needed
class _Zip:
    """The release's zip on the server, read from a place on, to and fro only by asking anew."""

    def __init__(self, c: httpx.Client, url: str, size: int, stop):
        self.c, self.url, self.size, self.stop = c, url, size, stop
        self.r, self.cm, self.at, self.it, self.buf = None, None, 0, None, b""
        self.took = 0

    def close(self) -> None:
        if self.cm is not None:
            self.cm.__exit__(None, None, None)
        self.r = self.cm = self.it = None
        self.buf = b""

    def go(self, start: int, end: int) -> None:
        """Ready to read from `start`; `end`: what is wanted in this go."""
        if self.r is not None and 0 <= start - self.at <= NEAR and start < self.until:
            self.read(start - self.at)
            return
        self.close()
        self.cm = self.c.stream("GET", self.url, headers={"Range": f"bytes={start}-{end - 1}"})
        self.r = self.cm.__enter__()
        if self.r.status_code == 200 and start:
            raise NoRange()
        if self.r.status_code not in (200, 206):
            raise UpdateError(f"GitHub answered {self.r.status_code}.")
        self.at, self.until, self.it = start, end, self.r.iter_raw(1 << 16)

    def read(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            if self.stop():
                raise Stopped()
            if not self.buf:
                self.buf = next(self.it, b"")
                if not self.buf:
                    raise httpx.ReadError("the download broke off")
                self.took += len(self.buf)
            take = self.buf[:n - len(out)]
            out += take
            self.buf = self.buf[len(take):]
        self.at += n
        return bytes(out)


class NoRange(Exception):
    pass


class _Tail:
    """The end of the zip as a file `zipfile` can read its table of contents from."""

    def __init__(self, z: _Zip):
        self.z, self.pos, self.start, self.data = z, 0, z.size, b""

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, n, how=0):
        self.pos = n if how == 0 else self.pos + n if how == 1 else self.z.size + n
        return self.pos

    def read(self, n=-1):
        n = self.z.size - self.pos if n is None or n < 0 else min(n, self.z.size - self.pos)
        if self.pos < self.start:
            a = max(0, min(self.pos, self.start - (1 << 18)))
            self.z.go(a, self.start)
            self.data, self.start = self.z.read(self.start - a) + self.data, a
            self.z.close()
        out = self.data[self.pos - self.start:self.pos - self.start + n]
        self.pos += len(out)
        return out


def _sha(p: Path, stop=lambda: False) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while part := f.read(1 << 20):
            if stop():
                raise Stopped()
            h.update(part)
    return h.hexdigest()


def read_list(data: bytes) -> dict:
    """{path: {"s": size, "h": SHA-256}} – refused when a path could lead out of the program's folder."""
    got = json.loads(data.decode("utf-8"))["files"]
    for p, f in got.items():
        bits = p.split("/")
        if not p or p.startswith("/") or "\\" in p or ":" in p or any(b in ("", ".", "..") for b in bits) or \
                not ASCII_NAME.match(bits[0]) or bits[0].lower() == WORK or not re.fullmatch(r"[0-9a-f]{64}", f["h"]) or int(f["s"]) < 0:
            raise UpdateError(f"The list of files names a place that isn't allowed ({p[:60]}) – not used.")
    return got


def _old_list(folder: Path) -> dict:
    try:
        return read_list((folder / LIST).read_bytes())
    except (OSError, ValueError, KeyError, UpdateError):
        return {}


def _put(src, dst: Path, size: int, sha: str) -> bool:
    """Write the pieces `src` gives to `dst` – only if they are exactly the file meant."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    h, n = hashlib.sha256(), 0
    with open(tmp, "wb") as f:
        for part in src:
            n += len(part)
            if n > size:
                break
            h.update(part)
            f.write(part)
    if n != size or h.hexdigest() != sha:
        tmp.unlink(missing_ok=True)
        return False
    os.replace(tmp, dst)
    return True


def _unpack(z: _Zip, info: zipfile.ZipInfo):
    """The pieces of one file of the zip, unpacked."""
    head = z.read(30)
    if head[:4] != b"PK\x03\x04":
        raise UpdateError("The downloaded package is damaged – nothing was changed. Try again.")
    a, b = struct.unpack("<HH", head[26:30])
    z.read(a + b)
    left = info.compress_size
    un = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    while left:
        part = z.read(min(left, 1 << 18))
        left -= len(part)
        try:
            yield un.decompress(part) if un else part
        except zlib.error:
            raise UpdateError("The downloaded package is damaged – nothing was changed. Try again.") from None
    if un:
        yield un.flush()


def needed(folder: Path, files: dict, stop=lambda: False, tell=None) -> tuple[list[str], list[str]]:
    """(what this copy has already, what must come from the net) – what is ready in `_update\\new` is neither."""
    have, get = [], []
    for i, (p, f) in enumerate(files.items()):
        if stop():
            raise Stopped()
        if tell and i % 50 == 0:
            tell(i / max(1, len(files)))
        done, mine = folder / WORK / "new" / p, folder / p
        if done.is_file() and done.stat().st_size == f["s"] and _sha(done, stop) == f["h"]:
            continue
        ok = mine.is_file() and mine.stat().st_size == f["s"] and _sha(mine, stop) == f["h"]
        (have if ok else get).append(p)
    return have, get


def prepare(up: Update, folder: Path | None = None, proxy: str = "", tell=lambda text, part: None, stop=lambda: False) -> dict:
    """Everything the new version needs, checked, in `_update\\new`. Stopped or cut off: the next try goes on where it was. Returns
    {"items", "got" (bytes from the net)}."""
    folder = folder or root()
    work = folder / WORK
    new = work / "new"
    try:
        new.mkdir(parents=True, exist_ok=True)
        t = work / "try.tmp"
        t.write_text("x", encoding="ascii")
        t.unlink()
    except OSError:
        raise UpdateError(f"Windows doesn't let Rangvo write in its own folder ({folder}). Move the Rangvo folder to a place of yours – "
                          "for example Documents – and try again.") from None
    (work / "ready.json").unlink(missing_ok=True)
    try:
        with _client(proxy) as c:
            tell("Reading the list of files…", 0.0)
            raw = _small(c, up.files["url"], 40_000_000)
            if hashlib.sha256(raw).hexdigest() != up.files["sha256"]:
                raise UpdateError("The list of files isn't the one that was signed – nothing was changed.")
            files = read_list(raw)
            if shutil.disk_usage(folder).free < sum(f["s"] for f in files.values()) + SPARE:
                need = (sum(f["s"] for f in files.values()) + SPARE) / 1e9
                raise UpdateError(f"Not enough space on this disk: the update needs {need:.1f} GB free for a moment. Nothing was changed.")
            _drop_others(new, files)
            have, get = needed(folder, files, stop, lambda part: tell("Looking what this copy has already…", 0.15 * part))
            for i, p in enumerate(have):
                if stop():
                    raise Stopped()
                if i % 20 == 0:
                    tell("Taking over what hasn't changed…", 0.15 + 0.15 * i / max(1, len(have)))
                _copy(folder / p, new / p)
            got = _fetch(c, up, files, get, new, tell, stop) if get else 0
        tell("Checking…", 0.97)
        _keep_extras(folder, new, files)
        (new / LIST).write_bytes(raw)
    except Stopped:
        raise
    except Exception as e:
        if isinstance(e, OSError) and not isinstance(e, httpx.HTTPError) and getattr(e, "errno", None) == 28:
            raise UpdateError("The disk is full. Nothing was changed.") from e
        raise _words(e) from e
    items = sorted({p.split("/")[0] for p in files} | {p.split("/")[0] for p in _old_list(folder)} | {LIST}, key=lambda n: (n == "Rangvo.exe", n))
    ready = {"version": up.version, "release": up.release, "from": __version__, "notes": up.notes, "items": items, "got": got}
    (work / "ready.json").write_text(json.dumps(ready), encoding="utf-8")
    tell("Ready.", 1.0)
    return ready


def _copy(a: Path, b: Path) -> None:
    b.parent.mkdir(parents=True, exist_ok=True)
    tmp = b.with_name(b.name + ".part")
    shutil.copy2(a, tmp)
    os.replace(tmp, b)


def _drop_others(new: Path, files: dict) -> None:
    """What lies in `new` from another try and doesn't belong to this version."""
    for p in sorted(new.rglob("*"), reverse=True):
        rel = p.relative_to(new).as_posix()
        if p.is_dir():
            if not any(p.iterdir()):
                p.rmdir()
        elif rel not in files:
            p.unlink()


def _keep_extras(folder: Path, new: Path, files: dict) -> None:
    """Files in the program's own folders that no version brought (an engine fetched into bin\\, say) go along."""
    old = _old_list(folder)
    for top in sorted({p.split("/")[0] for p in files if "/" in p}):
        base = folder / top
        if not base.is_dir() or not old and top == "_internal":          # (no list of the old version: it can't be told apart there)
            continue
        for p in base.rglob("*"):
            rel = p.relative_to(folder).as_posix()
            if p.is_file() and rel not in files and rel not in old and "__pycache__" not in rel:
                _copy(p, new / rel)


def _fetch(c: httpx.Client, up: Update, files: dict, get: list[str], new: Path, tell, stop) -> int:
    """The files `get` out of the zip on the server."""
    whole, took, tries = new.parent / "whole.zip", 0, 0
    while True:
        z = _Zip(c, up.zip["url"], int(up.zip["size"]), stop)
        try:
            with zipfile.ZipFile(_Tail(z)) as t:
                infos = {i.filename: i for i in t.infolist()}
            left = [p for p in get if not (new / p).is_file()]
            missing = [p for p in left if up.prefix + p not in infos]
            if missing:
                raise UpdateError(f"The new version isn't complete on GitHub ({missing[0]}) – try again later.")
            todo = sorted((infos[up.prefix + p].header_offset, p) for p in left)
            total = sum(infos[up.prefix + p].compress_size for p in get) or 1
            base = total - sum(infos[up.prefix + p].compress_size for _o, p in todo)
            ends = [o + 30 + 2 * len((up.prefix + p).encode()) + 200 + infos[up.prefix + p].compress_size for o, p in todo]
            began = z.took
            for n, (o, p) in enumerate(todo):
                k = n
                while k + 1 < len(todo) and todo[k + 1][0] - ends[k] <= NEAR:
                    k += 1
                z.go(o, min(z.size, ends[k]))
                pieces = _told(_unpack(z, infos[up.prefix + p]), z, base - began, total, tell)
                if not _put(pieces, new / p, files[p]["s"], files[p]["h"]):
                    raise UpdateError(f"A downloaded file isn't the one that was signed ({p}) – nothing was changed.")
            return took + z.took
        except NoRange:                                          # (a server that only gives the whole file)
            z.close()
            return took + _all_of_it(c, up, files, get, new, whole, tell, stop)
        except (httpx.HTTPError, zipfile.BadZipFile) as e:
            took += z.took
            tries += 1
            if tries > 4:
                if isinstance(e, zipfile.BadZipFile):
                    raise UpdateError("The package on GitHub is damaged – nothing was changed.") from e
                raise
            for _ in range(10 * tries):
                if stop():
                    raise Stopped() from None
                time.sleep(PAUSE)
        finally:
            z.close()


def _told(parts, z: _Zip, base: int, total: int, tell):
    for part in parts:
        done = min(total, base + z.took)
        tell(f"Downloading what is new – {done / 1e6:.0f} of {total / 1e6:.0f} MB", 0.3 + 0.65 * done / total)
        yield part


PAUSE = 0.2


def _all_of_it(c, up, files, get, new, whole: Path, tell, stop) -> int:
    size, n = int(up.zip["size"]), 0
    h = hashlib.sha256()
    with c.stream("GET", up.zip["url"]) as r, open(whole, "wb") as f:
        if r.status_code != 200:
            raise UpdateError(f"GitHub answered {r.status_code}.")
        for part in r.iter_raw(1 << 18):
            if stop():
                raise Stopped()
            n += len(part)
            if n > size:
                break
            h.update(part)
            f.write(part)
            tell(f"Downloading – {n / 1e6:.0f} of {size / 1e6:.0f} MB", 0.3 + 0.6 * n / size)
    if n != size or h.hexdigest() != up.zip["sha256"].lower():
        whole.unlink(missing_ok=True)
        raise UpdateError("The downloaded package isn't the one that was signed – nothing was changed. Try again.")
    with zipfile.ZipFile(whole) as z:
        for p in get:
            with z.open(up.prefix + p) as src:
                if not _put(iter(lambda src=src: src.read(1 << 20), b""), new / p, files[p]["s"], files[p]["h"]):
                    raise UpdateError(f"A downloaded file isn't the one that was signed ({p}) – nothing was changed.")
    whole.unlink(missing_ok=True)
    return n


# ------------------------------------------------------------------ the change-over
BAT = r"""@echo off
setlocal
title Rangvo is being updated
rem Written by Rangvo (udp\self_update.py). It changes the program over to the new version that lies in _update\new and starts
rem it; if the new version doesn't start, it puts the old one back. Your settings, library and downloads are not touched.
rem If the PC was switched off in the middle: double-click this file, it goes on where it was.
cd /d "%~dp0.."
set "LOG=_update\update_log.txt"
echo.
echo   Rangvo is being updated to @VERSION@.
echo   This window closes by itself. Please don't switch the PC off now.
echo.
>"%LOG%" echo %date% %time% to @VERSION@
del "_update\started.txt" "_update\failed.txt" 2>nul
if "%~1"=="" goto :closed
set N=0
:wait
tasklist /fi "PID eq %~1" 2>nul | find " %~1 " >nul
if errorlevel 1 goto :closed
set /a N+=1
if %N% gtr 90 (
    echo   Rangvo is still open, so nothing was changed.
    >>"%LOG%" echo not closed
    >"_update\failed.txt" echo open
    ping -n 6 127.0.0.1 >nul
    exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto :wait
:closed
if not exist "_update\old" mkdir "_update\old"
@SWAP@
>>"%LOG%" echo changed over
echo   Starting the new Rangvo...
start "" "Rangvo.exe" --after-update
set N=0
:look
if exist "_update\started.txt" goto :good
set /a N+=1
if %N% gtr @SECONDS@ goto :bad
ping -n 2 127.0.0.1 >nul
goto :look
:good
>>"%LOG%" echo started
echo   Done.
exit /b 0

:bad
>>"%LOG%" echo did not start
taskkill /f /im Rangvo.exe >nul 2>nul
ping -n 3 127.0.0.1 >nul
echo   The new version did not start.
set "WHY=start"
goto :back

:back
echo   Putting your old version back...
if not exist "_update\bad" mkdir "_update\bad"
@BACK@
>"_update\failed.txt" echo %WHY%
>>"%LOG%" echo old version back
start "" "Rangvo.exe" --update-failed
exit /b 1

:swap
rem %1 = a file or folder of the program: the old one goes to _update\old, the new one takes its place
rem (%2 = new: only the new version has it)
if "%~2"=="new" goto :in
if not exist "%~1" goto :in
if exist "_update\old\%~1" goto :in
set T=0
:out
move "%~1" "_update\old\%~1" >nul 2>nul
if not exist "%~1" goto :in
set /a T+=1
if %T% gtr @TRIES@ (
    >>"%LOG%" echo in use: %~1
    set "WHY=busy"
    exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto :out
:in
if not exist "_update\new\%~1" exit /b 0
if exist "%~1" exit /b 0
move "_update\new\%~1" "%~1" >nul 2>nul
if exist "%~1" exit /b 0
>>"%LOG%" echo could not put in: %~1
set "WHY=busy"
exit /b 1

:undo
if not exist "_update\old\%~1" goto :fresh
if exist "%~1" move "%~1" "_update\bad\%~1" >nul 2>nul
move "_update\old\%~1" "%~1" >nul 2>nul
exit /b 0
:fresh
rem (a part only the new version has)
if "%~2"=="new" if exist "%~1" move "%~1" "_update\bad\%~1" >nul 2>nul
exit /b 0
"""


def write_bat(folder: Path, ready: dict, seconds: int = 90, tries: int = 45) -> Path:
    """The change-over as plain Windows commands. `seconds`: how long the new version may take to show its window."""
    items = ready["items"]
    if not items or any(not ASCII_NAME.match(n) or n == WORK for n in items):
        raise UpdateError("The new version has a file name Windows commands can't handle – download it by hand.")
    fresh = {n: "" if (folder / n).exists() else " new" for n in items}
    swap = [f'call :swap "{n}"{fresh[n]}\nif errorlevel 1 goto :back' for n in items]
    back = [f'call :undo "{n}"{fresh[n]}' for n in items]
    text = BAT.replace("@VERSION@", re.sub(r"[^0-9A-Za-z .\-]", "", f"{ready['version']}")).replace("@SECONDS@", str(seconds)) \
        .replace("@TRIES@", str(tries)).replace("@SWAP@", "\n".join(swap)).replace("@BACK@", "\n".join(back))
    p = folder / WORK / "finish_update.bat"
    p.write_text(text, encoding="ascii", newline="\r\n")
    return p


def ready(folder: Path | None = None) -> dict | None:
    """A new version that is fetched and checked and waits for the change-over."""
    folder = folder or root()
    try:
        r = json.loads((folder / WORK / "ready.json").read_text(encoding="utf-8"))
        return r if number(r["version"]) > number(__version__) else None
    except (OSError, ValueError, KeyError):
        return None


def change_over(folder: Path | None = None, pid: int | None = None, **k) -> subprocess.Popen:
    """Start the change-over in a window of its own; it waits till this process has ended. (The old folder from an earlier update goes.)"""
    folder = folder or root()
    r = ready(folder)
    if r is None:
        raise UpdateError("There is no new version waiting.")
    for n in ("old", "bad"):
        shutil.rmtree(folder / WORK / n, ignore_errors=True)
    if (folder / WORK / "old").exists():
        raise UpdateError("Files of the last update are still in use. Restart the PC and try again.")
    bat = write_bat(folder, r, **k)
    env = {n: v for n, v in os.environ.items() if not n.upper().startswith(("_PYI", "_MEI"))}    # (the new .exe finds its own files)
    return subprocess.Popen(["cmd", "/c", str(bat), str(pid or os.getpid())], cwd=str(folder), env=env,
                            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True)


def started(folder: Path | None = None) -> None:
    """The new version is up: the change-over may end. The entry in Windows' list of programs gets the new number."""
    folder = folder or root()
    try:
        (folder / WORK / "started.txt").write_text(__version__, encoding="ascii")
        (folder / WORK / "ready.json").unlink(missing_ok=True)
    except OSError as e:
        log.warning("the update couldn't be marked as started: %s", e)
    if sys.platform == "win32" and kind(folder) == "installed":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
                                r"\{6B8E2A41-3C55-4E8B-9D3A-0F5C2B7D9E11}_is1", 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, __version__)
        except OSError:
            pass


def why_failed(folder: Path | None = None) -> str:
    """After `--update-failed`: what happened, in words; what is left of the try is thrown away."""
    folder = folder or root()
    try:
        why = (folder / WORK / "failed.txt").read_text(encoding="ascii").strip()
    except OSError:
        why = ""
    shutil.rmtree(folder / WORK, ignore_errors=True)
    if why == "busy":
        return ("The update could not be finished, because a file of Rangvo was in use by another program (often the browser). Your old version "
                "is back, nothing was lost. Close the browser and try again.")
    return "The new version did not start on this PC, so your old version is back. Nothing was lost."


def tidy(folder: Path | None = None) -> None:
    """At an ordinary start: the old version is thrown away once the new one has shown that it starts."""
    folder = folder or root()
    work = folder / WORK
    if (work / "started.txt").is_file():
        shutil.rmtree(work, ignore_errors=True)
