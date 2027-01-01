"""Phase 82 – never lose your work: unsaved PDF changes are copied every few seconds into the app's own folder
(<data>/recovery), and removed again once they are saved, closed or discarded. If the app or the PC stops before that
(a crash, a power cut, a forced end), the next start lists them and offers to restore each one.

One entry = <key>.pdf (the PDF as it was, password-protected PDFs keep their protection) + <key>.json:
  {"target": the file Save writes to, "tool": "edit" | "review" | "forms", "name", "saved_at", "pages",
   "target_mtime": the target's modification time when copied, "run": which start of the app wrote it}.
Nothing here is ever sent anywhere; entries older than KEEP_DAYS are removed."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from pathlib import Path

from .paths import data_dir

log = logging.getLogger(__name__)
RUN = uuid.uuid4().hex[:12]            # this start of the app
KEEP_DAYS = 30
kept: set[str] = set()                 # the copies this start wrote and didn't remove (Phase 132: nothing kept = the
#                                        autosave needn't ask the disk – every few seconds, in the window's thread)
TOOL_NAMES = {"edit": "Edit text & pictures", "review": "Comment & mark up", "forms": "Forms",
              "reader": "Reader – highlights and notes"}                  # (Phase 92: the Reader too)


def folder() -> Path:
    p = data_dir() / "recovery"
    p.mkdir(parents=True, exist_ok=True)
    return p


def key(tool: str, target: str) -> str:
    norm = os.path.normcase(os.path.abspath(target or ""))
    return f"{tool}-{hashlib.sha1(norm.encode('utf-8', 'replace')).hexdigest()[:16]}"


def save(tool: str, target: str, data: bytes, pages: int = 0) -> str:
    """Keep this copy (replacing the last one for the same file and tool). Returns its key."""
    k = key(tool, target)
    d = folder()
    try:
        mt = os.path.getmtime(target)
    except OSError:
        mt = 0.0
    meta = {"target": target, "tool": tool, "name": os.path.basename(target) or "Untitled.pdf",
            "saved_at": time.time(), "pages": pages, "target_mtime": mt, "run": RUN}
    for name, blob in ((f"{k}.pdf", data), (f"{k}.json", json.dumps(meta, ensure_ascii=False).encode("utf-8"))):
        tmp = d / (name + ".part")
        tmp.write_bytes(blob)
        os.replace(tmp, d / name)              # (whole or not at all – a crash mid-write keeps the last copy)
        kept.add(k)
    return k


def remove(k: str) -> None:
    gone = True
    for ext in (".pdf", ".json", ".pdf.part", ".json.part"):
        try:
            (folder() / f"{k}{ext}").unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            gone = False
            log.warning("recovery: couldn't remove %s%s: %s", k, ext, e)
    if gone:                                   # (else: the next autosave tries again)
        kept.discard(k)


def entries() -> list[dict]:
    """Every copy kept (newest first), with "key" and "pdf" (its path) added. Old ones are removed on the way."""
    out = []
    now = time.time()
    for j in folder().glob("*.json"):
        k = j.stem
        pdf = j.with_suffix(".pdf")
        try:
            meta = json.loads(j.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            remove(k)
            continue
        if not pdf.is_file() or now - float(meta.get("saved_at", 0)) > KEEP_DAYS * 86400:
            remove(k)
            continue
        meta.update(key=k, pdf=str(pdf))
        out.append(meta)
    return sorted(out, key=lambda m: -float(m.get("saved_at", 0)))


def pending() -> list[dict]:
    """Copies left by an earlier start that didn't end normally – the ones to offer back."""
    return [m for m in entries() if m.get("run") != RUN]


def mine() -> list[dict]:
    return [m for m in entries() if m.get("run") == RUN]


def clear_mine() -> None:
    """The app is closing normally (every unsaved PDF was asked about): this start's copies go."""
    for m in mine():
        remove(m["key"])


def changed_since(meta: dict) -> bool:
    """The target file was changed (by something else) after this copy was made."""
    try:
        return os.path.getmtime(meta["target"]) > float(meta.get("target_mtime") or 0) + 2
    except OSError:
        return False
