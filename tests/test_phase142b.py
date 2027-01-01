"""Phase 142, step 2 – the Downloads page: small pictures, the arrow with the details, one row per playlist."""
from __future__ import annotations

import subprocess
import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)
from .test_phase99 import win  # noqa: F401  (the main window, 1366 × 768)
from .test_phase141 import pump

MB = 1024 ** 2


def _put(m, tmp_path, name, st="completed", **k):
    from udp.models import DownloadItem
    f = dict(size=100 * MB, downloaded=100 * MB if st == "completed" else 40 * MB if st != "queued" else 0, kind="media",
             category="Video", save_dir=str(tmp_path), filename=name, status=st, duration=754.0, width=1920, height=1080,
             created_at=1000 + len(m.items), position=len(m.items))
    f.update(k)
    it = DownloadItem(url=f"https://www.youtube.com/watch?v={len(m.items):011d}", **f)
    if st == "completed" and name:
        (tmp_path / name).write_bytes(b"x")
    with m.lock:
        m.items[it.id] = it
    return it


def _list(m, tmp_path, states, title="A trip", key="p1", **k):
    return [_put(m, tmp_path, f"part {n}.mp4", st, playlist_id=key, playlist_title=title, playlist_index=n,
                 playlist_url="https://www.youtube.com/playlist?list=" + key, **k) for n, st in enumerate(states, 1)]


@pytest.fixture()
def dl(qapp_85, win, tmp_path):  # noqa: F811
    win.m.queue_running = False
    win.show_page("downloads")
    return win.downloads


def _show(qapp, v):
    v.rebuild()
    pump(qapp, 0.1)


def _click_arrow(qapp, v, it, double=False):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    r = [x.id for x in v.model.rows].index(it.id)
    at = v.name_cell.arrow_rect(v.table.visualRect(v.model.index(r, 0)), v.model.levels[r]).center()
    (QTest.mouseDClick if double else QTest.mouseClick)(v.table.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    pump(qapp, 0.05)


def _kinds(v):
    return [r.kind for r in v.model.rows]


# ------------------------------------------------------------------ the arrow and the details
def test_the_arrow_opens_the_details_and_selects_nothing(qapp_85, dl, tmp_path):  # noqa: F811
    it = _put(dl.m, tmp_path, "coffee.mp4")
    _show(qapp_85, dl)
    got = []
    dl.open_requested.connect(lambda p, w: got.append((p, w)))
    _click_arrow(qapp_85, dl, it)
    assert _kinds(dl) == ["media", "details"] and dl.selected() == [] and got == []
    box = dl.boxes[0]
    assert box.lines["Length"].full == "12 min 34 s" and box.lines["Quality"].full == "1080p  ·  1920 × 1080  ·  MP4"
    assert box.lines["Folder"].full == str(tmp_path)
    assert box.isVisible() and box.width() > 800 and dl.table.rowHeight(1) == 150 and dl.table.rowHeight(0) == 48
    box.play_b.click()
    box.edit_b.click()
    assert got == [(it.path, "player"), (it.path, "edit")]
    dl.table.selectRow(0)
    _click_arrow(qapp_85, dl, it)
    assert _kinds(dl) == ["media"] and dl.selected() == [it]                 # (what was selected stays selected)
    _click_arrow(qapp_85, dl, it, double=True)                               # never plays the video
    assert got == [(it.path, "player"), (it.path, "edit")]


def test_buttons_that_cant_work_yet_look_so(qapp_85, dl, tmp_path):  # noqa: F811
    it = _put(dl.m, tmp_path, "half.mp4", "downloading")
    _show(qapp_85, dl)
    _click_arrow(qapp_85, dl, it)
    box = dl.boxes[0]
    assert box.play_b.isEnabled() and not box.edit_b.isEnabled()
    it.status = "completed"
    (tmp_path / "half.mp4").write_bytes(b"x")
    dl.tick()
    assert box.edit_b.isEnabled()                                            # (without closing and opening it)
    it2 = _put(dl.m, tmp_path, "", "queued", duration=0, width=0, height=0, media_title="Later")
    _show(qapp_85, dl)
    _click_arrow(qapp_85, dl, it2)
    b = next(b for b in dl.boxes if b.it is it2)
    assert b.lines["Length"].full == b.lines["Quality"].full == "Not known yet" and not b.play_b.isEnabled()


def test_a_double_click_still_opens_and_the_details_are_no_row(qapp_85, dl, tmp_path):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    it = _put(dl.m, tmp_path, "coffee.mp4")
    dl.model.opened.add(it.id)
    _show(qapp_85, dl)
    got = []
    dl.open_requested.connect(lambda p, w: got.append((p, w)))
    vp = dl.table.viewport()
    c = dl.table.visualRect(dl.model.index(0, 0)).center()
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, c)
    assert dl.selected() == [it]
    QTest.mouseDClick(vp, Qt.LeftButton, Qt.NoModifier, c)
    assert got == [(it.path, "")]
    dl._double_clicked(dl.model.index(1, 0))
    assert len(got) == 1 and not dl.model.flags(dl.model.index(1, 0)) & Qt.ItemIsSelectable
    QTest.mouseMove(vp, QPoint(900, dl.table.rowViewportPosition(1) + 20))
    dl.hover.light(1)
    assert not dl.hover.isVisible()


def test_every_row_has_its_own_height_after_opening_and_closing(qapp_85, dl, tmp_path):  # noqa: F811
    its = [_put(dl.m, tmp_path, f"v{n}.mp4") for n in range(4)]
    _show(qapp_85, dl)

    def right():
        return [dl.table.rowHeight(r) for r in range(len(dl.model.rows))] == \
            [150 if x.kind == "details" else 48 for x in dl.model.rows]
    for it in (its[1], its[3], its[1], its[2], its[3]):
        _click_arrow(qapp_85, dl, it)
        assert right(), _kinds(dl)
    dl.search.setText("v2")
    assert right() and len(dl.model.rows) == 2


def test_the_arrow_keys_open_and_close(qapp_85, dl, tmp_path):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    _put(dl.m, tmp_path, "coffee.mp4")
    _show(qapp_85, dl)
    dl.window().activateWindow()
    dl.table.setFocus()
    dl.table.setCurrentIndex(dl.model.index(0, 0))
    pump(qapp_85, 0.1)
    for key, want in ((Qt.Key_Left, 1), (Qt.Key_Right, 2), (Qt.Key_Right, 2), (Qt.Key_Left, 1)):
        QTest.keyClick(dl.table, key)
        pump(qapp_85, 0.05)
        assert len(dl.model.rows) == want


def test_other_files_have_no_arrow(qapp_85, dl, tmp_path):  # noqa: F811
    from udp.gui.download_rows import ARROW_ROLE
    _put(dl.m, tmp_path, "a.pdf", kind="http", category="Documents")
    _put(dl.m, tmp_path, "b.mp3", category="Music")
    _show(qapp_85, dl)
    assert [dl.model.data(dl.model.index(r, 0), ARROW_ROLE) for r in range(2)] == ["", ""]


# ------------------------------------------------------------------ playlists
def test_a_playlist_is_one_row_that_opens_to_its_videos(qapp_85, dl, tmp_path):  # noqa: F811
    from udp.gui.downloads_view import C_STATUS, status_text
    kids = _list(dl.m, tmp_path, ["completed", "completed", "downloading", "queued"])
    _put(dl.m, tmp_path, "alone.mp4")
    _show(qapp_85, dl)
    assert _kinds(dl) == ["media", "playlist"]
    row = dl.model.rows[1]
    assert row.count_text == "2 of 4" and row.progress == pytest.approx(60) and status_text(row) == "Downloading"
    assert [dl.chips[k].text() for k in ("all", "active", "queued", "completed")] == \
        ["All  2", "Downloading  1", "Queued", "Completed  1"]
    _click_arrow(qapp_85, dl, row)
    assert dl.model.rows[2:] == kids and dl.model.levels == [0, 0, 1, 1, 1, 1]
    _click_arrow(qapp_85, dl, kids[1])                                       # a video inside has its own details
    assert _kinds(dl) == ["media", "playlist", "media", "media", "details", "media", "media"]
    _click_arrow(qapp_85, dl, row)
    assert _kinds(dl) == ["media", "playlist"]
    kids[2].status, kids[3].status = "completed", "failed"
    dl.tick()
    assert dl.model.data(dl.model.index(1, C_STATUS)) == "1 of 4 failed"
    dl._double_clicked(dl.model.index(1, 0))                                 # (a double click opens it too)
    assert len(dl.model.rows) == 7                                           # (the video's details were left open)


def test_the_whole_size_is_never_a_guess(dl, tmp_path, qapp_85):  # noqa: F811
    from udp.gui.downloads_view import second_line, size_text
    kids = _list(dl.m, tmp_path, ["completed", "downloading", "queued"])
    _show(qapp_85, dl)
    row = dl.model.rows[0]
    assert size_text(row) == "140 of 300 MB"
    kids[2].size = None
    dl.tick()
    assert row.size is None and size_text(row) == "140.00 MB"
    dl.m.speed_of = lambda i: 2 * MB if i == kids[1].id else 0
    assert second_line(dl.model, row) == "2.00 MB/s"                         # (no time left without the whole size)


def test_what_is_done_to_the_row_is_done_to_its_videos(qapp_85, dl, tmp_path, monkeypatch):  # noqa: F811
    kids = _list(dl.m, tmp_path, ["completed", "downloading", "queued", "failed"])
    _show(qapp_85, dl)
    dl.table.selectRow(0)
    assert dl.selected() == kids
    did = []
    monkeypatch.setattr(dl.m, "pause", lambda i: did.append(("pause", i)))
    monkeypatch.setattr(dl.m, "start_many", lambda ids: did.append(("start", ids)))
    row = dl.model.rows[0]
    dl._ring_clicked(row)
    assert did[0] == ("pause", kids[2].id)                                   # (the waiting one first)
    did.clear()
    kids[1].status = kids[2].status = "paused"
    dl.tick()
    dl._ring_clicked(row)
    assert did == [("start", [kids[1].id, kids[2].id, kids[3].id])]
    dl._remove(dl.selected(), False)
    pump(qapp_85, 0.1)
    assert dl.model.rows == [] and (tmp_path / "part 1.mp4").exists()


def test_one_video_of_a_playlist_is_a_video(qapp_85, dl, tmp_path):  # noqa: F811
    kids = _list(dl.m, tmp_path, ["completed", "completed"])
    dl.m.items.pop(kids[0].id)
    _show(qapp_85, dl)
    assert dl.model.rows == [kids[1]] and dl.model.levels == [0]


def test_the_search_finds_a_video_inside_a_closed_playlist(qapp_85, dl, tmp_path):  # noqa: F811
    kids = _list(dl.m, tmp_path, ["completed"] * 5)
    _put(dl.m, tmp_path, "other.mp4")
    _show(qapp_85, dl)
    dl.search.setText("part 3")
    assert dl.model.rows[1:] == [kids[2]] and dl.model.rows[0].kind == "playlist"
    dl.search.setText("a trip")
    assert _kinds(dl) == ["playlist"]
    dl.search.clear()
    dl.show_all()
    assert _kinds(dl) == ["media", "playlist"]


def test_the_place_in_a_long_list_is_kept(qapp_85, dl, tmp_path):  # noqa: F811
    for n in range(40):
        _put(dl.m, tmp_path, f"v{n}.mp4")
    _show(qapp_85, dl)
    bar = dl.table.verticalScrollBar()
    bar.setValue(20)
    at = bar.value()
    _click_arrow(qapp_85, dl, dl.model.rows[dl.table.rowAt(60)])
    assert at > 0 and bar.value() == at


def test_a_list_of_hundreds_opens_at_once(qapp_85, dl, tmp_path):  # noqa: F811
    _list(dl.m, tmp_path, ["queued"] * 400)
    _show(qapp_85, dl)
    t = time.perf_counter()
    dl.toggle(dl.model.rows[0])
    qapp_85.processEvents()
    first = time.perf_counter() - t
    t = time.perf_counter()
    dl.tick()
    qapp_85.processEvents()
    assert len(dl.model.rows) == 401 and first < 0.4 and time.perf_counter() - t < 0.2, first


# ------------------------------------------------------------------ where the playlist and the facts come from
def test_the_link_grabber_keeps_the_playlist_together(qapp_85, win, monkeypatch):  # noqa: F811
    from udp import grabber
    from udp.engine.media_engine import MediaInfo
    url = "https://www.youtube.com/playlist?list=PLx"
    info = MediaInfo(url, "A trip", True, entries=[(f"https://www.youtube.com/watch?v={n:011d}", f"Day {n}") for n in range(3)],
                     entry_facts=[{"duration": 60.0 * n, "thumb": f"https://i.example/{n}.jpg"} for n in range(3)])
    monkeypatch.setattr(grabber, "get_info", lambda *a, **k: info)
    links = grabber._media_links(url, win.s)
    assert [x.playlist["index"] for x in links] == [1, 2, 3]
    win.m.queue_running = False
    monkeypatch.setattr(win.m, "_launch", lambda item: None)
    win.show_page("grabber")
    g = win.grabber
    g.add_links(links)
    g.download(False)
    got = sorted(win.m.list_items(), key=lambda i: i.playlist_index)
    assert len({i.playlist_id for i in got}) == 1 and got[0].playlist_title == "A trip" and got[2].duration == 120
    assert [i.media_title for i in got] == ["Day 0", "Day 1", "Day 2"] and got[1].thumb_url == "https://i.example/1.jpg"
    again = win.m.db.load_all()                                              # (and after Rangvo was closed)
    assert {i.playlist_title for i in again} == {"A trip"}
    win.downloads.rebuild()
    assert _kinds(win.downloads) == ["playlist"]


def test_facts_of_a_video_come_with_its_details():
    from udp.engine.media_engine import note_facts, thumb_of
    from udp.models import DownloadItem
    it = DownloadItem(url="https://x.org/1")
    note_facts(it, {"duration": 12.5, "thumbnail": "https://x/big.jpg", "requested_formats": [
        {"width": 1920, "height": 1080}, {"acodec": "aac"}]})
    assert (it.duration, it.width, it.height, it.thumb_url) == (12.5, 1920, 1080, "https://x/big.jpg")
    note_facts(it, {})
    assert it.height == 1080                                                 # (nothing said: what was known stays)
    assert thumb_of({"thumbnails": [{"url": "s", "width": 120}, {"url": "l", "width": 1280}, {"url": "m", "width": 480}]}) == "m"
    assert thumb_of({}) == ""


def test_a_playlist_goes_a_few_at_a_time(settings, tmp_path, monkeypatch):
    from types import SimpleNamespace as NS

    from udp.db import Database
    from udp.manager import DownloadManager
    m = DownloadManager(settings, Database(tmp_path / "t.db"), autostart_loop=False)
    m.queue_running = False                                                  # (started by hand: also with the queue stopped)
    settings.max_parallel = 2
    begun = []

    def launch(item):
        item.status = "downloading"
        begun.append(item.id)
        m.jobs[item.id] = NS(item=item)
    monkeypatch.setattr(m, "_launch", launch)
    ids = [m.add(f"https://www.youtube.com/watch?v={n:011d}", kind="media", playlist_id="p").id for n in range(5)]
    other = m.add("https://www.youtube.com/watch?v=zzzzzzzzzzz", kind="media").id
    m._start_waiting()
    assert begun == ids[:2] + [other]                                        # (anything else starts at once, as before)
    m.jobs.pop(ids[0])
    m.items[ids[0]].status = "completed"
    m._start_waiting()
    assert begun[3:] == [ids[2]]
    m.start(ids[4])                                                          # one asked for by name: now
    m._start_waiting()
    assert begun[4:] == [ids[4]]
    m.jobs.clear()
    for i in ids:
        m.items[i].status = "paused"
    begun.clear()
    m.start_many(ids)
    m._start_waiting()
    assert begun == ids[:2]


# ------------------------------------------------------------------ the pictures
def _video(path, size="320x180"):
    from udp.tools import ffmpeg_exe
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=red:s={size}:d=3:r=10", "-pix_fmt", "yuv420p",
                    str(path)], check=True)


def test_a_finished_video_gets_its_picture_and_facts_from_the_file(qapp_85, dl, tmp_path):  # noqa: F811
    from udp import row_pics
    it = _put(dl.m, tmp_path, "red.mp4", duration=0, width=0, height=0)
    _video(tmp_path / "red.mp4", "180x320")
    _show(qapp_85, dl)
    end = time.time() + 120             # (27 Dec, his PC while busy: 20 s for one start of FFmpeg, the answer after 22 s)
    while time.time() < end and it.id not in dl.pictures.small:
        pump(qapp_85, 0.05)
    pump(qapp_85, 0.1)
    assert (it.width, it.height) == (180, 320) and it.duration == pytest.approx(3, abs=0.2)
    assert row_pics.quality_text(it.width, it.height) == "180p"
    c = dl.pictures.small[it.id].toImage().pixelColor(90, 50)
    assert c.red() > 180 and c.green() < 60
    im = dl.table.viewport().grab().toImage()                                # … and it is what the row shows
    k, r = im.devicePixelRatio(), dl.table.visualRect(dl.model.index(0, 0))
    assert im.pixelColor(int((r.x() + 60) * k), int(r.center().y() * k)).red() > 180
    assert dl.m.db.load_all() and next(i for i in dl.m.db.load_all() if i.id == it.id).height == 320
    f = row_pics.picture_file(it.id)
    assert f.is_file()
    dl.m.remove(it.id)
    assert not f.exists() and (tmp_path / "red.mp4").exists()


def test_the_sites_picture_is_used_and_a_bad_one_does_no_harm(settings, tmp_path, monkeypatch):
    import io

    from PIL import Image

    from udp import grabber, row_pics
    from udp.models import DownloadItem
    b = io.BytesIO()
    Image.new("RGB", (1280, 720), "blue").save(b, "WEBP")
    asked = []
    monkeypatch.setattr(grabber, "fetch_preview", lambda url, s, **k: asked.append(url) or b.getvalue())
    it = DownloadItem(url="https://x.org/1", thumb_url="https://i.x.org/1.webp", status="downloading")
    path, _f = row_pics.work(it, settings)
    with Image.open(path) as im:
        assert im.format == "JPEG" and im.size == (480, 270)
    assert row_pics.work(it, settings)[0] == path and len(asked) == 1        # (asked for once)
    monkeypatch.setattr(grabber, "fetch_preview", lambda *a, **k: b"<html>")
    assert row_pics.work(DownloadItem(url="https://x.org/2", thumb_url="https://i.x.org/2.jpg"), settings) == ("", {})
    hid = DownloadItem(url="https://x.org/3", thumb_url="https://i.x.org/3.jpg", public_only=True)
    monkeypatch.setattr(grabber, "fetch_preview", lambda *a, **k: asked.append("no"))
    row_pics.work(hid, settings)
    assert "no" not in asked


# ------------------------------------------------------------------ the look
@pytest.mark.parametrize("skin", ["Clean", "Dark"])
def test_five_columns_and_long_names_fit_at_1366(qapp_85, dl, tmp_path, skin):  # noqa: F811
    from udp.gui import theme
    from udp.gui.downloads_view import C_ETA, C_FROM, C_NAME, C_SPEED
    theme.apply(qapp_85, skin)
    try:
        _put(dl.m, tmp_path, "x.mp4", "downloading")
        _show(qapp_85, dl)
        t = dl.table
        assert all(t.isColumnHidden(c) for c in (C_FROM, C_SPEED, C_ETA)) and t.columnWidth(C_NAME) >= 500
        assert not t.horizontalScrollBar().isVisible()
        im = t.viewport().grab().toImage()                                   # every colour is one of the skin's
        assert im.pixelColor(2, 4).name() in (theme.PANEL, theme.ALT)
    finally:
        theme.apply(qapp_85, "Clean")


def test_a_long_word_about_the_graphics_card_doesnt_widen_the_window(qapp_85, win):  # noqa: F811
    win.show_page("video")
    tabs = win.page("video").tabs
    tabs.setCurrentIndex(tabs.count() - 1)
    label = win.converter_tab.gpu_label
    pump(qapp_85, 0.5)
    label.setText("Graphics card: Not available on this PC – " + "the driver is older than this FFmpeg wants " * 5)
    pump(qapp_85, 0.1)
    assert win.minimumSizeHint().width() <= 1366 and win.width() == 1366
    assert "driver" in label.toolTip() and label.text().count("…") == 1


def test_an_order_of_a_column_that_is_gone_becomes_the_newest_first(settings, tmp_path, qapp_85):  # noqa: F811
    from udp.db import Database
    from udp.gui.downloads_view import C_ADDED, C_SPEED, DownloadsModel
    from udp.manager import DownloadManager
    settings.downloads_sort = [C_SPEED, True]
    m = DownloadManager(settings, Database(tmp_path / "s.db"), autostart_loop=False)
    assert DownloadsModel(m).sort == (C_ADDED, True)
