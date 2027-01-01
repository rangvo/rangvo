"""The Editor's unsaved work, kept (Phase 137): the newest state in `autosave.udpvideo` (offered back after Rangvo ended
without saving) and up to KEEP earlier versions in the folder `versions` (Project → Earlier versions).

Written off the window's thread, first to a new file that is really on the disk (fsync) and only then put in the old one's
place – a forced end or a power cut in the middle leaves the last whole one."""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

log = logging.getLogger(__name__)
KEEP = 10
APART = 60.0                              # seconds between two kept versions – ten of them reach back ten minutes and more
_NAME = re.compile(r"^(\d{8}-\d{6})(?:-(\d+))?\.udpvideo$")


class Keeper:
    def __init__(self, folder: str):
        self.folder = folder
        self.path = os.path.join(folder, "autosave.udpvideo")
        self.versions_dir = os.path.join(folder, "versions")
        self.lock = threading.Lock()
        self.number = 0                                      # (an older state never overwrites a newer one)
        self.written = 0
        self.last_version = 0.0
        self.last_text = ""

    def put(self, project, of: str, wait: bool = True) -> None:
        """Keep this state (a project nobody changes any more – the screen's own copy)."""
        self.number += 1
        n = self.number
        if wait:
            self._write(n, project, of)
        else:
            threading.Thread(target=self._write, args=(n, project, of), daemon=True, name="udp-autosave").start()

    def _write(self, n: int, project, of: str) -> None:
        try:
            d = project.to_dict()
            d["autosave_of"] = of
            text = json.dumps(d)
            with self.lock:
                if n <= self.written:
                    return
                self.written = n
                put(self.path, text)
                now = time.monotonic()
                if project.clips and text != self.last_text and (not self.last_version or
                                                                 now - self.last_version >= APART):
                    self.last_version, self.last_text = now, text
                    self._version(text)
        except Exception as e:  # noqa: BLE001  (a full disk: said in the log, editing goes on)
            log.warning("autosave: %s", e)

    def _version(self, text: str) -> None:
        os.makedirs(self.versions_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        same = [int(m.group(2) or 1) for f in os.listdir(self.versions_dir) if (m := _NAME.match(f)) and m.group(1) == stamp]
        out = os.path.join(self.versions_dir, f"{stamp}-{max(same) + 1}.udpvideo" if same else f"{stamp}.udpvideo")
        put(out, text)
        for old in self._files()[KEEP:]:
            os.remove(os.path.join(self.versions_dir, old))

    def _files(self) -> list[str]:
        try:
            fs = [f for f in os.listdir(self.versions_dir) if _NAME.match(f)]
        except OSError:
            return []
        return sorted(fs, key=lambda f: (_NAME.match(f).group(1), len(f), f), reverse=True)

    def versions(self) -> list[tuple[str, float, str]]:
        """[(path, when, the project's name)], the newest first."""
        out = []
        for f in self._files():
            p = os.path.join(self.versions_dir, f)
            try:
                with open(p, encoding="utf-8") as fh:
                    d = json.load(fh)
                name = os.path.splitext(os.path.basename(d.get("autosave_of") or ""))[0] or "Not saved yet"
                out.append((p, time.mktime(time.strptime(_NAME.match(f).group(1), "%Y%m%d-%H%M%S")), name))
            except (OSError, ValueError):
                continue
        return out

    def clear(self) -> None:
        """The work is saved (or thrown away): nothing to offer back. The versions stay."""
        with self.lock:
            self.written = self.number                       # (one still being written is dropped)
            try:
                os.remove(self.path)
            except OSError:
                pass


def into_place(tmp: str, path: str, wait: float = 2.0) -> None:
    """os.replace, patient on Windows: a virus scanner or a player opening the file at this very moment refuses it for
    some milliseconds ("Access is denied") – then it is tried again for a short while."""
    end = time.monotonic() + wait
    while True:
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.03)


def put(path: str, text: str) -> None:
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    into_place(tmp, path)
