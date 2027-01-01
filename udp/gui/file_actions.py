"""One shared "what can I do with this file?" menu (Phase 42).

Every surface that shows a finished file – the Downloads list, the Library, later the global search – offers the
same verbs for it, each routed to the in-app tool that already handles it (`MainWindow.open_file_in_app`). So a PDF
is "Open in PDF Tools / Make searchable (OCR)" wherever you meet it, a video is "Play / Edit video", and you never
have to remember which page a tool lives on.

`file_actions(path)` returns the verbs that fit a file; `add_file_actions(menu, open_fn, path, …)` puts them on a
QMenu. `open_fn(path, where)` is the surface's own router call – the Downloads list emits a signal, the Library
emits one too, both wired to `open_file_in_app`. The `where` strings are exactly that method's vocabulary:
"player", "edit" (Quick edit), "editor", "library", "pdf:edit", "pdf:ocr", "images", and anything else → the converter.
"""
from __future__ import annotations

import os

from ..audio_tags import TAG_EXTS
from ..formats import BOOK_EXTS
from ..formats import IMAGE_INPUT_EXTS
from ..utils import CATEGORIES
from . import theme

# text-ish "books" the Library's own text view can't really do better than a plain open
_NOT_LIBRARY = {".html", ".htm", ".txt", ".svg", ".md", ".xhtml"}
# Phase 44: books the e-book converter is offered for (web pages / Markdown are left out – they aren't books)
_EBOOK = {".epub", ".mobi", ".azw", ".azw3", ".fb2", ".cbz", ".cbr", ".xps", ".oxps", ".pdf", ".txt"}


def file_actions(path: str) -> list[tuple[str, str, str]]:
    """[(label, icon, where)] – the in-app tools that fit this file, best first. `where` matches
    `MainWindow.open_file_in_app`. Universal "Open with Windows" / "Show in folder" are added by the menu helper."""
    ext = os.path.splitext(path or "")[1].lower()
    video, music = CATEGORIES["Video"], CATEGORIES["Music"]
    out: list[tuple[str, str, str]] = []
    if ext in video | music:
        out.append(("Play", "play-circle-outline", "player"))
    if ext in video:
        out.append(("Edit video…", "wand-sparkles", "edit"))                      # (Phase 140: Quick edit)
        out.append(("Open in the Editor", "movie-open-edit-outline", "editor"))
    if ext in music:
        out.append(("Convert audio…", "music-note-outline", "convert"))
    if ext in TAG_EXTS:
        out.append(("Edit tags & cover…", "tag-text-outline", "tags"))            # Phase 44
    if ext in BOOK_EXTS and ext not in _NOT_LIBRARY:
        out.append(("Read in Library", "book-open-variant", "library"))
    if ext == ".pdf":
        out.append(("Open in PDF Tools", "file-pdf-box", "pdf:edit"))
        out.append(("Make searchable (OCR)", "text-recognition", "pdf:ocr"))
        out.append(("Convert to EPUB / text…", "book-arrow-right-outline", "ebook"))   # Phase 44
    elif ext in IMAGE_INPUT_EXTS:
        out.append(("Edit / convert image…", "image-edit-outline", "images"))
        out.append(("Crop, text, tables on the page…", "crop", "pdf:edit"))       # (30 Dec 2026)
        out.append(("Enhance the photo…", "auto-fix", "images:enhance"))
        out.append(("Make searchable (OCR)", "text-recognition", "pdf:ocr"))
    elif ext in _EBOOK:
        out.append(("Convert e-book format…", "book-sync-outline", "ebook"))        # Phase 44
    return out


def batch_actions(paths: list[str]) -> list[tuple[str, str, str]]:
    """Phase 44: verbs for several files at once (an album, a pile of books) – the same everywhere they're offered.
    Only when every file fits; `where` is "tags" or "ebook"."""
    exts = {os.path.splitext(p)[1].lower() for p in paths}
    out = []
    if len(paths) > 1 and exts <= TAG_EXTS:
        out.append((f"Edit tags of {len(paths)} songs…", "tag-text-outline", "tags"))
    if len(paths) > 1 and exts <= _EBOOK:
        out.append((f"Convert {len(paths)} e-books…", "book-sync-outline", "ebook"))
    return out


def add_file_actions(menu, open_fn, path: str, *, skip=(), os_open=True, reveal=True, parent=None):
    """Append the standard "act on this file" verbs to `menu`.

    open_fn(path, where): the surface's router (a signal's .emit, or MainWindow.open_file_in_app).
    skip: `where` values to leave out (e.g. the Library skips "library" – you're already there).
    os_open / reveal: also add "Open with Windows" and "Show in folder" (off where the surface adds its own).
    """
    for label, icon, where in file_actions(path):
        if where in skip:
            continue
        menu.addAction(theme.icon(icon), label, (lambda w=where: open_fn(path, w)))
    if os_open:
        from .. import system
        menu.addAction(theme.icon("open-in-app"), "Open with Windows", lambda: system.open_path(path))
    if reveal:
        from .files import show_in_folder
        menu.addAction(theme.icon("folder-open-outline"), "Show in folder", lambda: show_in_folder(parent, path))
    return menu
