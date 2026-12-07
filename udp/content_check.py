"""Is the finished download what its name says? (Phase 45)

Two things go wrong with direct links, and both used to end as a "completed" download:

* **A web page instead of the file** – a login page, a "click here to download" page, an error page. A server that
  says "text/html" is already caught before downloading (http_engine's WebPageError); this catches the ones that
  label the page as a PDF / a binary file / an attachment. The "PDF" won't open and nothing says why. Now the download fails with a plain message, and the page is kept beside it as
  `name (web page).html` so you can open it and see what the site wanted.
* **A Windows program pretending to be something harmless** – `invoice.pdf` or `photo.jpg` that is really an
  `.exe`. That is how malware is spread. Now the download fails and the file is renamed `invoice.pdf.blocked`, a name
  that can't be double-clicked into running.

Only direct-link downloads are checked (video sites, galleries and torrents have their own engines), only the first
2 KB are read, and only file types that have a clear signature or must never be a program. A file that merely looks
a bit unusual for its type is left alone – this is not a guess at "corrupted", only these two clear cases.
Settings → Connection → "Check that downloaded files are what they claim to be" turns it off.
"""
from __future__ import annotations

import os

from .postprocess import ChecksumError

HEAD_BYTES = 2048

# documents, pictures, music, video, books – none of these may ever be a Windows program
HARMLESS = {".pdf", ".epub", ".mobi", ".azw", ".azw3", ".djvu", ".djv", ".doc", ".docx", ".xls", ".xlsx", ".ppt",
            ".pptx", ".odt", ".ods", ".odp", ".rtf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif",
            ".tiff", ".heic", ".avif", ".mp3", ".m4a", ".flac", ".ogg", ".oga", ".opus", ".wav", ".aac", ".wma",
            ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".3gp", ".cbz", ".cbr", ".fb2"}
# where a web page in place of the file is a real failure (also programs and archives: an HTML "setup.exe")
EXPECT_FILE = HARMLESS | {".zip", ".7z", ".rar", ".gz", ".tgz", ".tar", ".iso", ".exe", ".msi", ".apk", ".dmg",
                          ".deb", ".rpm", ".bin", ".img"}


class ContentError(ChecksumError):
    """The file isn't what its name says – the download fails (handled like a checksum mismatch)."""


def inspect(path: str) -> tuple[str, str]:
    """('ok' | 'web page' | 'disguised', message) for a finished file."""
    from .finder import sniff
    ext = os.path.splitext(path)[1].lower()
    if ext not in EXPECT_FILE:
        return "ok", ""
    try:
        with open(path, "rb") as f:
            head = f.read(HEAD_BYTES)
    except OSError:
        return "ok", ""
    if not head:
        return "ok", ""
    verdict, msg = sniff(head, ext)
    if verdict == "disguised" and ext in HARMLESS:
        return verdict, msg
    if verdict == "web page":
        return verdict, msg
    return "ok", ""


def _set_aside(path: str, new_name: str) -> str:
    from .utils import unique_path
    dest = str(unique_path(os.path.dirname(path), new_name))
    try:
        os.replace(path, dest)
        return os.path.basename(dest)
    except OSError:
        return ""


def content_postprocessor(item, path: str, settings) -> None:
    """Registered first on the download manager (before extracting, converting, folder rules)."""
    from .models import Kind
    if item.kind != Kind.HTTP.value or not getattr(settings, "check_download_content", True):
        return
    if not os.path.isfile(path):
        return
    verdict, msg = inspect(path)
    if verdict == "ok" or (verdict == "web page" and getattr(item, "allow_html", False)):
        return
    name = os.path.basename(path)
    if verdict == "web page":
        stem = os.path.splitext(name)[0]
        kept = _set_aside(path, f"{stem} (web page).html")
        if kept:
            item.filename = kept
        raise ContentError(f"Not the file: {msg}." + (f" The page was kept as {kept} – open it to see what the site "
                                                       "wants (a login, a button to press)." if kept else ""))
    kept = _set_aside(path, name + ".blocked")
    if kept:
        item.filename = kept
    raise ContentError(f"Blocked: {msg} – a common way malware is spread." +
                       (f" It was kept as {kept} and can't be run by double-clicking." if kept else ""))
