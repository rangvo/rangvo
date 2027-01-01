"""Phase 42 – Cohesion: one shared "act on this file" menu, and consistent drag-and-drop routing.

The verbs a file offers (`file_actions`) and the menu builder (`add_file_actions`) are tested directly; the GUI
surfaces (Downloads, Library) are checked to expose the shared routing so the same verbs reach `open_file_in_app`.
"""
import pytest

from udp.gui.file_actions import add_file_actions, file_actions


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _wheres(path):
    return [w for _l, _i, w in file_actions(path)]


def test_each_file_type_offers_the_right_tools():
    assert _wheres("movie.mp4") == ["player", "edit", "editor"]       # play, Quick edit, the Editor (Phase 140)
    assert _wheres("clip.mkv") == ["player", "edit", "editor"]
    assert _wheres("song.mp3") == ["player", "convert", "tags"]       # play, convert audio, tags (Phase 44)
    assert _wheres("novel.epub") == ["library", "ebook"]              # read, convert format (Phase 44)
    assert _wheres("scan.pdf") == ["library", "pdf:edit", "pdf:ocr", "ebook"]  # read, PDF tools, OCR, → EPUB
    # edit image, crop or edit it as a page, enhance (both new on 30 Dec 2026: the ways on were there, but nowhere offered)
    assert _wheres("photo.jpg") == ["images", "pdf:edit", "images:enhance", "pdf:ocr"]
    assert _wheres("archive.zip") == []                              # no in-app tool – only the universal verbs
    assert _wheres("page.html") == []                               # a book ext the Library's text view won't do better


def test_menu_builds_the_verbs_and_routes_them(app):
    from PySide6.QtWidgets import QMenu
    routed = []
    menu = add_file_actions(QMenu(), lambda p, w: routed.append((p, w)), "/d/scan.pdf")
    labels = [a.text() for a in menu.actions() if a.text()]
    assert labels == ["Read in Library", "Open in PDF Tools", "Make searchable (OCR)",
                      "Convert to EPUB / text…", "Open with Windows", "Show in folder"]
    for a in menu.actions():
        if a.text() == "Make searchable (OCR)":
            a.trigger()
    assert routed == [("/d/scan.pdf", "pdf:ocr")]                     # the verb reached the surface's router


def test_skip_and_universal_flags(app):
    from PySide6.QtWidgets import QMenu
    # the Library skips "Read in Library" (you're already there) and here we drop the OS/folder verbs
    menu = add_file_actions(QMenu(), lambda p, w: None, "/d/book.pdf", skip=("library",), os_open=False, reveal=False)
    labels = [a.text() for a in menu.actions() if a.text()]
    assert labels == ["Open in PDF Tools", "Make searchable (OCR)", "Convert to EPUB / text…"]   # no Library / universal


def test_an_unhandled_file_still_gets_the_universal_verbs(app):
    from PySide6.QtWidgets import QMenu
    menu = add_file_actions(QMenu(), lambda p, w: None, "/d/data.bin")
    assert [a.text() for a in menu.actions() if a.text()] == ["Open with Windows", "Show in folder"]


def test_surfaces_expose_the_shared_routing(app):
    from udp.gui.downloads_view import DownloadsView
    from udp.gui.library_page import LibraryPage
    assert type(LibraryPage.open_in_app).__name__ == "Signal"        # Library → open_file_in_app
    assert type(DownloadsView.open_requested).__name__ == "Signal"   # Downloads → open_file_in_app (same vocabulary)
