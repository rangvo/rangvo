"""After-download rules (Phase 24, points 3.2 and 3.3).

Folder rules – where a finished download goes:
    {"name", "enabled", "category", "exts", "site", "min_mb", "max_mb", "folder", "rename"}
    Every filled-in condition must match (empty = any). The first matching rule wins. `folder` may use
    %VARIABLES%, ~ and the same {tokens} as `rename`: {name} {ext} {site} {category} {date}.
    Applied to single-file downloads (direct links, video sites); not to image galleries (many files in their
    own folder) or torrents (the files are kept open for seeding).

Convert rules – what to convert after a download:
    {"enabled", "exts", "to", "delete_source"}
    `to` is a picture format (jpg, png, webp, avif – done by the image converter, which also reads HEIC/RAW), a
    converter preset (mp4_h264, mp3, …) or "docx" (PDF → Word, slow – only if you add the rule yourself).
    Conversions go into the converter queue, one at a time, so downloads don't slow down.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import shutil
from urllib.parse import urlsplit

from .utils import category_for, sanitize_filename, unique_path

log = logging.getLogger(__name__)

# (offered in Settings → After download; off until switched on)
DEFAULT_CONVERT_RULES = [
    {"enabled": False, "exts": "heic heif", "to": "jpg", "delete_source": False},
    {"enabled": False, "exts": "webm mkv", "to": "mp4_h264", "delete_source": False},
    {"enabled": False, "exts": "m4a opus ogg wav flac", "to": "mp3", "delete_source": False},
]
IMAGE_TARGETS = ("jpg", "png", "webp", "avif")


def _exts(text: str) -> set[str]:
    return {e.lower().lstrip(".") for e in re.split(r"[\s,;]+", text or "") if e.strip(". ")}


def site_of(item) -> str:
    """The website a download came from: the page it was found on, else its own address."""
    for u in (getattr(item, "page_url", ""), getattr(item, "referer", ""), getattr(item, "url", "")):
        try:
            host = (urlsplit(u).hostname or "").lower()
        except ValueError:
            host = ""
        if host:
            return host[4:] if host.startswith("www.") else host
    return ""


def _site_matches(host: str, sites: str) -> bool:
    for s in re.split(r"[\s,;]+", (sites or "").lower()):
        s = re.sub(r"^[a-z]+://", "", s).split("/")[0].lstrip("*.").removeprefix("www.")
        if s and (host == s or host.endswith("." + s)):
            return True
    return False


# ====================================================================== folders
def match_folder(rules: list[dict], item, path: str) -> dict | None:
    if not path or not os.path.isfile(path):
        return None
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    size_mb = os.path.getsize(path) / 1_048_576
    category = category_for(os.path.basename(path))
    host = site_of(item)
    for r in rules or []:
        try:
            if not r.get("enabled", True) or not (r.get("folder") or r.get("rename")):
                continue
            if r.get("category") and r["category"] != category:
                continue
            if r.get("exts") and ext not in _exts(r["exts"]):
                continue
            if r.get("site") and not _site_matches(host, r["site"]):
                continue
            if float(r.get("min_mb") or 0) and size_mb < float(r["min_mb"]):
                continue
            if float(r.get("max_mb") or 0) and size_mb > float(r["max_mb"]):
                continue
            return r
        except (TypeError, ValueError):                    # a broken rule never stops a download
            continue
    return None


def _tokens(item, path: str) -> dict:
    stem, ext = os.path.splitext(os.path.basename(path))
    when = dt.datetime.fromtimestamp(getattr(item, "finished_at", None) or dt.datetime.now().timestamp())
    vals = {"name": stem, "ext": ext.lstrip("."), "site": site_of(item) or "unknown site",
            "category": category_for(os.path.basename(path)), "date": when.strftime("%Y-%m-%d")}
    return {k: sanitize_filename(v, "x") for k, v in vals.items()}


def _expand(template: str, tokens: dict) -> str:
    return re.sub(r"\{(name|ext|site|category|date)\}", lambda m: tokens[m.group(1)], template)


def target_for(rule: dict, item, path: str, download_dir: str) -> str:
    """Where the rule puts this file (not created yet)."""
    tok = _tokens(item, path)
    folder = os.path.dirname(path)
    if rule.get("folder"):
        folder = os.path.expandvars(os.path.expanduser(_expand(rule["folder"].strip(), tok)))
        if not os.path.isabs(folder):
            folder = os.path.join(download_dir, folder)          # (a relative folder = inside the download folder)
    name = os.path.basename(path)
    if rule.get("rename"):
        new = sanitize_filename(_expand(rule["rename"].strip(), tok), "")
        if new:
            if not os.path.splitext(new)[1] and tok["ext"]:
                new += "." + tok["ext"]
            name = new
    return os.path.join(os.path.normpath(folder), name)


def apply_folder_rule(rule: dict, item, path: str, download_dir: str) -> str:
    """Move (and rename) the finished file. Returns its new path."""
    target = target_for(rule, item, path, download_dir)
    if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(path)):
        return path
    folder = os.path.dirname(target)
    os.makedirs(folder, exist_ok=True)
    final = str(unique_path(folder, os.path.basename(target)))
    shutil.move(path, final)                                # (a rename on the same drive, a copy otherwise)
    log.info("folder rule %r: %s -> %s", rule.get("name", ""), path, final)
    return final


# ===================================================================== converting
def match_convert(rules: list[dict], path: str) -> dict | None:
    if not path or not os.path.isfile(path):
        return None
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    for r in rules or []:
        if r.get("enabled") and r.get("to") and ext in _exts(r.get("exts", "")) and ext != r["to"]:
            return r
    return None


def convert_job_for(rule: dict, path: str, item_id: str = ""):
    from .converter import PRESETS, ConvertJob
    from .formats import IMAGE_INPUT_EXTS
    to = rule["to"]
    opts = {"delete_source": True} if rule.get("delete_source") else {}
    ext = os.path.splitext(path)[1].lower()
    if to == "docx":
        if ext != ".pdf":
            return None
        return ConvertJob([path], "pdf_word", "docx", opts, "", source_download=item_id)
    if to in IMAGE_TARGETS and ext in IMAGE_INPUT_EXTS:
        return ConvertJob([path], "image", to, opts, "", source_download=item_id)
    if to in PRESETS:
        return ConvertJob([path], "convert", to, opts, "", source_download=item_id)
    return None
