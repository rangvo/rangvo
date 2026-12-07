"""2.45.1 – a renamed or moved download folder: finished downloads showed "File deleted" although nothing was
deleted. The list now finds the files again (at start, after Settings changes the download folder, Downloads →
More → Find moved files…, and right-click → Find the file…). Nothing on disk is moved or changed."""
import os

import pytest

from udp.db import Database
from udp.manager import DownloadManager
from udp.models import DownloadItem, Status


def _done(m, save_dir, name, data=b"x" * 5000, kind="http", write=True):
    os.makedirs(save_dir, exist_ok=True)
    p = os.path.join(save_dir, name)
    if write:
        with open(p, "wb") as f:
            f.write(data)
    it = DownloadItem(url=f"https://example.com/{name}", kind=kind, filename=name, save_dir=save_dir,
                      size=len(data), downloaded=len(data))
    m.add_item(it, start_now=False)
    it.status = Status.COMPLETED.value
    m._persist(it)
    return it


@pytest.fixture()
def mgr(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "r.db"))
    m.stop_queue() if hasattr(m, "stop_queue") else None
    yield m
    m.shutdown()


def test_a_renamed_folder_with_category_subfolders_is_found_again(mgr, tmp_path):
    old = tmp_path / "Rangvo Downloads"
    a = _done(mgr, str(old / "Video"), "talk.mp4")
    b = _done(mgr, str(old / "Music"), "song.mp3", b"y" * 3000)
    c = _done(mgr, str(old), "notes.pdf", b"z" * 100)
    os.rename(old, tmp_path / "My Downloads")                      # what the owner did
    assert {i.id for i in mgr.missing_files()} == {a.id, b.id, c.id}
    seen = []
    mgr.listeners.append(lambda ev, it: seen.append((ev, it.id if it else None)))
    found, left = mgr.relocate_missing([str(tmp_path / "My Downloads")])
    assert (found, left) == (3, 0) and not mgr.missing_files()
    assert mgr.get(a.id).path == str(tmp_path / "My Downloads" / "Video" / "talk.mp4")
    assert mgr.get(b.id).path == str(tmp_path / "My Downloads" / "Music" / "song.mp3")
    assert {("changed", a.id), ("changed", b.id), ("changed", c.id)} <= set(seen)
    # kept after a restart (written to the database)
    m2 = DownloadManager(mgr.settings, Database(tmp_path / "r.db"))
    try:
        assert m2.get(a.id).save_dir == str(tmp_path / "My Downloads" / "Video") and not m2.missing_files()
    finally:
        m2.shutdown()


def test_a_file_moved_elsewhere_in_the_tree_is_found_by_name_and_size(mgr, tmp_path):
    it = _done(mgr, str(tmp_path / "dl" / "Video"), "clip.mp4", b"a" * 4096)
    new = tmp_path / "Archive" / "2026" / "holiday"
    new.mkdir(parents=True)
    os.rename(tmp_path / "dl" / "Video" / "clip.mp4", new / "clip.mp4")
    assert mgr.relocate_missing([str(tmp_path / "Archive")]) == (1, 0)
    assert mgr.get(it.id).path == str(new / "clip.mp4")


def test_same_name_twice_the_size_decides_and_a_wrong_file_is_not_taken(mgr, tmp_path):
    it = _done(mgr, str(tmp_path / "dl"), "report.pdf", b"r" * 5000)
    os.remove(it.path)
    (tmp_path / "pick" / "a").mkdir(parents=True)
    (tmp_path / "pick" / "b").mkdir(parents=True)
    (tmp_path / "pick" / "a" / "report.pdf").write_bytes(b"q" * 900)          # another report – not it
    (tmp_path / "pick" / "b" / "report.pdf").write_bytes(b"r" * 5000)         # the same size – it
    assert mgr.relocate_missing([str(tmp_path / "pick")]) == (1, 0)
    assert mgr.get(it.id).path == str(tmp_path / "pick" / "b" / "report.pdf")
    # only a different-size file of that name, and not a unique close match: still missing
    it2 = _done(mgr, str(tmp_path / "dl"), "film.mkv", b"f" * 100_000)
    os.remove(it2.path)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "film.mkv").write_bytes(b"f" * 10)
    (tmp_path / "other" / "x").mkdir()
    (tmp_path / "other" / "x" / "film.mkv").write_bytes(b"f" * 20)
    assert mgr.relocate_missing([str(tmp_path / "other")]) == (0, 1)
    assert mgr.get(it2.id).save_dir == str(tmp_path / "dl")                  # untouched


def test_a_converted_file_unique_name_close_size_is_taken(mgr, tmp_path):
    it = _done(mgr, str(tmp_path / "dl"), "song.m4a", b"s" * 10_000)
    os.remove(it.path)
    (tmp_path / "new" / "deep").mkdir(parents=True)
    (tmp_path / "new" / "deep" / "song.m4a").write_bytes(b"s" * 10_300)     # tags written after: +3 %
    assert mgr.relocate_missing([str(tmp_path / "new")]) == (1, 0)


def test_galleries_unfinished_and_present_files_are_left_alone(mgr, tmp_path):
    here = _done(mgr, str(tmp_path / "dl"), "ok.zip")
    g = _done(mgr, str(tmp_path / "dl" / "album"), "album", kind="gallery", write=False)
    part = DownloadItem(url="https://example.com/p.iso", filename="p.iso", save_dir=str(tmp_path / "gone"))
    mgr.add_item(part, start_now=False)
    ids = {i.id for i in mgr.missing_files()}
    assert here.id not in ids and g.id not in ids and part.id not in ids
    assert mgr.relocate_missing([str(tmp_path)]) == (0, 0)


def test_find_the_file_points_one_download_at_the_users_pick(mgr, tmp_path):
    it = _done(mgr, str(tmp_path / "dl"), "book.epub")
    os.makedirs(tmp_path / "Books")
    os.rename(it.path, tmp_path / "Books" / "Book (renamed).epub")
    assert not mgr.locate_file(it.id, str(tmp_path / "nothing.epub"))
    assert mgr.locate_file(it.id, str(tmp_path / "Books" / "Book (renamed).epub"))
    assert mgr.get(it.id).path == str(tmp_path / "Books" / "Book (renamed).epub") and not mgr.missing_files()


def _window(settings, tmp_path, m):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from udp.converter import ConverterQueue
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    return MainWindow(m, ConverterQueue(settings, m.db), Bridge())


def _wait(cond, t=10):
    import time
    from PySide6.QtWidgets import QApplication
    end = time.time() + t
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_the_window_finds_them_by_itself_and_the_list_stops_saying_deleted(mgr, settings, tmp_path, monkeypatch):
    from udp.gui import downloads_view as dv
    old = tmp_path / "Old name"
    it = _done(mgr, str(old / "Video"), "a.mp4")
    os.rename(old, tmp_path / "New name")
    w = _window(settings, tmp_path, mgr)
    try:
        w.downloads.rebuild()
        row = next(r for r, x in enumerate(w.downloads.model.rows) if x.id == it.id)
        assert "deleted" in dv.status_text(w.downloads.model.rows[row]).lower()
        # the owner sets the renamed folder in Settings – the same call open_settings makes when it changed
        settings.download_dir = str(tmp_path / "New name")
        w.relocate_downloads([settings.download_dir])
        assert _wait(lambda: not mgr.missing_files())
        assert _wait(lambda: "deleted" not in dv.status_text(w.downloads.model.rows[row]).lower())
        assert "Found 1" in w.statusBar().currentMessage()
    finally:
        w.close()


def test_settings_changing_the_folder_starts_the_search(mgr, settings, tmp_path, monkeypatch):
    from udp.gui import main_window as mw
    w = _window(settings, tmp_path, mgr)
    calls = []
    monkeypatch.setattr(w, "relocate_downloads", lambda roots, tell=False: calls.append(roots))

    class FakeDlg:
        def __init__(self, s, parent):
            import dataclasses
            self.new = dataclasses.replace(s, download_dir=str(tmp_path / "renamed"))

        def exec(self):
            return True

        def result_settings(self):
            return self.new
    monkeypatch.setattr(mw, "SettingsDialog", FakeDlg)
    monkeypatch.setattr(mw.config, "save", lambda s: None)
    try:
        w.open_settings()
        assert calls == [[str(tmp_path / "renamed")]]
        calls.clear()
        w.open_settings()                                   # the same folder again: no search
        assert calls == []
    finally:
        w.close()


def test_more_menu_and_right_click_offer_the_search(mgr, settings, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox
    it = _done(mgr, str(tmp_path / "x" / "Video"), "v.mp4")
    os.rename(tmp_path / "x", tmp_path / "y")
    w = _window(settings, tmp_path, mgr)
    try:
        texts = [a.text() for m in w.findChildren(QMenu) for a in m.actions()]
        assert "Find moved files…" in texts
        # More → Find moved files…: the user picks the folder, the message says what was found
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path / "y")))
        said = []
        monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: said.append(a[2])))
        w.find_moved_files()
        assert _wait(lambda: said) and "Found 1" in said[0] and not mgr.missing_files()
        # right-click a "File deleted" item → Find the file…
        os.rename(tmp_path / "y", tmp_path / "z")
        v = w.downloads
        v.rebuild()
        row = next(r for r, x in enumerate(v.model.rows) if x.id == it.id)
        v.table.selectRow(row)
        got = []

        def read_menu():
            pop = QApplication.activePopupWidget()
            if isinstance(pop, QMenu):
                got.extend(a.text() for a in pop.actions())
                pop.close()
        QTimer.singleShot(200, read_menu)
        v._context_menu(v.table.visualRect(v.model.index(row, 0)).center())
        assert "Find the file…" in got and any(t.startswith("Find moved files") for t in got)
        monkeypatch.setattr(QFileDialog, "getOpenFileName",
                            staticmethod(lambda *a, **k: (str(tmp_path / "z" / "Video" / "v.mp4"), "")))
        v.locate(mgr.get(it.id))
        assert mgr.get(it.id).path == str(tmp_path / "z" / "Video" / "v.mp4")
    finally:
        w.close()


def test_a_torrent_folder_is_found_and_main_looks_at_start(mgr, tmp_path):
    t = _done(mgr, str(tmp_path / "old" / "Torrents"), "Linux ISO", kind="torrent", write=False)
    os.makedirs(tmp_path / "old" / "Torrents" / "Linux ISO")
    (tmp_path / "old" / "Torrents" / "Linux ISO" / "a.iso").write_bytes(b"i" * 5000)
    os.rename(tmp_path / "old", tmp_path / "new")
    assert mgr.relocate_missing([str(tmp_path / "new")]) == (1, 0)
    assert mgr.get(t.id).path == str(tmp_path / "new" / "Torrents" / "Linux ISO")
    src = open(os.path.join(os.path.dirname(__file__), "..", "main.py"), encoding="utf-8").read()
    assert "win.relocate_downloads([win.s.download_dir])" in src
