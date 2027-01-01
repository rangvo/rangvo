"""30 Dec 2026 – a file dropped anywhere on Quick edit, the Editor or Convert goes into that job; the Player never opens in the middle
of it (before: only 9 % of Quick edit took the file). What a page can't use opens nothing by itself."""
import subprocess

import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QLineEdit

from udp import vtake
from udp.gui import drops
from udp.tools import ffmpeg_exe

from .test_night_free_copy import until, win  # noqa: F401
from .test_phase34 import app, pump  # noqa: F401

TABS = ("quick", "editor", "convert")


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("dropped files")
    run = lambda *a: subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", *a], check=True)      # noqa: E731
    run("testsrc2=s=320x180:d=2", str(d / "clip.mp4"))
    run("testsrc2=s=320x180:d=1", "-frames:v", "1", str(d / "pic.jpg"))
    run("sine=d=2", str(d / "song.mp3"))
    for n in ("paper.pdf", "book.epub", "film.torrent"):
        (d / n).write_bytes(b"%PDF-1.4 not real")
    (d / "logo.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><circle cx="50" cy="50" r="40" '
                                'fill="#d01020"/></svg>')
    p = pymupdf.open()
    p.new_page(width=300, height=150).draw_circle((150, 75), 60, fill=(0, 0, 1))
    p.save(d / "logo.pdf")
    p = pymupdf.open()
    for i in range(3):
        p.new_page().insert_textbox((50, 50, 540, 780), f"Page {i + 1}. " + "A page full of words to read. " * 30)
    p.save(d / "talk.pdf")
    (d / "clip.en.srt").write_text("1\n00:00:00,200 --> 00:00:00,800\nHello\n\n2\n00:00:01,200 --> 00:00:01,900\nWorld\n")
    (d / "warm.cube").write_text("LUT_3D_SIZE 2\n" + "".join(f"{r} {g} {b * 0.8}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1)))
    (d / "links.txt").write_text("https://example.org/one.zip\nhttps://example.org/two.zip\n")
    (d / "folder").mkdir()
    (d / "folder" / "inside.mp4").write_bytes((d / "clip.mp4").read_bytes())
    (d / "folder" / "note.txt").write_text("x")
    (d / "empty").mkdir()
    return d


def picture_clips(p):
    return [c for c in p.clips if p.track(c.track).kind == "video"]


def md(*paths):
    m = QMimeData()
    m.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    return m


def here(w, a, tab):
    w.show_page("video")
    vp = w.page("video")
    if tab == "editor":
        vp.show_editor()
    else:
        vp.tabs.setCurrentWidget(vp.quick if tab == "quick" else vp.converter)
    pump(a, 0.1)
    assert vp.drop_place() == tab
    return vp


def drop(w, m, at=(5, 5)):
    w.dropEvent(QDropEvent(QPointF(*at), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier))


def got(vp, tab):
    return {"quick": lambda: list(vp.quick.files), "convert": lambda: vp.converter.files.files(),
            "editor": lambda: [m.path for m in vp.editor.project.media.values()]}[tab]()


def taker(w, pt, m):
    """The part Qt gives a drag at this point to: the innermost one that accepts it."""
    c = w.childAt(pt) or w
    while c is not None:
        if c.acceptDrops():
            e = QDragEnterEvent(c.mapFrom(w, pt), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
            e.ignore()
            c.dragEnterEvent(e) if not hasattr(c.parentWidget(), "viewport") else c.parentWidget().dragEnterEvent(e)
            if e.isAccepted():
                return c
        if c is w:
            return None
        c = c.parentWidget()


@pytest.mark.parametrize("tab", TABS)
def test_every_spot_of_the_page_takes_a_video(win, app, files, tab):  # noqa: F811
    vp = here(win, app, tab)
    m = md(files / "clip.mp4")
    o = vp.mapTo(win, QPoint(0, 0))
    for y in range(o.y() + 4, o.y() + vp.height(), 24):
        for x in range(o.x() + 4, o.x() + vp.width(), 24):
            c = taker(win, QPoint(x, y), m)
            assert c is not win and not isinstance(c, QLineEdit), (x, y)  # (a field would take the file's address as text)


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("tab", TABS)
def test_you_stay_and_the_video_is_there(win, app, files, tab, beside):  # noqa: F811
    vp = here(win, app, tab)
    drop(win if beside else vp, md(files / "clip.mp4"))                  # (beside: on the side menu)
    assert until(lambda: any(f.endswith("clip.mp4") for f in got(vp, tab)), app)
    assert win.current_page() == "video" and vp.drop_place() == tab and not vp.drop_frame.isVisible()


def test_the_timeline_still_puts_it_where_you_drop_it(win, app, files):  # noqa: F811
    vp = here(win, app, "editor")
    ed = vp.editor
    tl, m = ed.timeline, md(files / "clip.mp4")
    row = next(r for r in tl.p.tracks if r.kind == "video")
    y = next(y for y in range(0, tl.viewport().height()) if tl.row_at(y) and tl.row_at(y)[0].id == row.id) + 4

    def onto(x, y):
        e = QDragMoveEvent(QPoint(x, y), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
        e.ignore()
        tl.dragMoveEvent(e)
        assert e.isAccepted()
        tl.dropEvent(QDropEvent(QPointF(x, y), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier))
    onto(3, y)                                                           # (the track's name: did nothing before)
    assert until(lambda: len(ed.project.media) == 1, app) and not ed.project.clips
    onto(tl.HEADER + 60, y)
    assert until(lambda: bool(ed.project.clips), app)
    assert ed.project.clips[0].track == row.id and win.current_page() == "video"
    ed.dirty = False


def test_a_file_the_page_cannot_use_opens_nothing(win, app, files, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(win, "open_file_in_app", lambda p, *a: opened.append(p))
    for tab, name, button in (("editor", "book.epub", "Read it"), ("quick", "book.epub", "Read it"),
                              ("convert", "paper.pdf", "Open the PDF")):
        vp = here(win, app, tab)
        win.next_bar.hide()
        drop(vp, md(files / name))
        pump(app, 0.1)
        assert win.current_page() == "video" and not opened and not got(vp, tab)
        assert win.next_bar.isVisible() and name in win.next_bar.text.text() and win.next_bar.buttons[0].text() == button
        win.next_bar.buttons[0].click()
        assert opened.pop().endswith(name)


def test_a_song_on_quick_edit_is_its_music(win, app, files):  # noqa: F811
    vp = here(win, app, "quick")
    drop(vp, md(files / "clip.mp4", files / "song.mp3"))
    assert len(vp.quick.files) == 1 and vp.quick.music.endswith("song.mp3") and vp.quick.rows["music"].tick.isChecked()
    assert not win.next_bar.isVisible()


def test_a_logo_on_quick_edit_goes_on_in_the_editor_with_the_video(win, app, files):  # noqa: F811
    vp = here(win, app, "quick")
    drop(vp, md(files / "clip.mp4"))
    drop(vp, md(files / "logo.svg"))
    assert vp.drop_place() == "quick" and win.next_bar.buttons[0].text() == "Open in the Editor"
    win.next_bar.buttons[0].click()
    p = lambda: vp.editor.project                                        # noqa: E731
    assert until(lambda: len(picture_clips(p())) == 2, app) and vp.drop_place() == "editor"
    vp.editor.dirty = False


def test_mixed_files_and_folders(win, app, files):  # noqa: F811
    vp = here(win, app, "quick")
    drop(vp, md(files / "clip.mp4", files / "paper.pdf", files / "folder"))
    assert [f.replace("\\", "/").rsplit("/", 1)[1] for f in vp.quick.files] == ["clip.mp4", "inside.mp4"]
    assert "paper.pdf" in win.next_bar.text.text()
    win.next_bar.hide()
    drop(vp, md(files / "empty"))
    assert "in this folder" in win.statusBar().currentMessage() and len(vp.quick.files) == 2


def test_a_project_opens_in_the_editor(win, app, files, monkeypatch):  # noqa: F811
    (files / "mine.udpvideo").write_text("{}")
    vp = here(win, app, "editor")
    seen = []
    monkeypatch.setattr(vp.editor, "open_project", seen.append)
    drop(vp, md(files / "mine.udpvideo"))
    assert len(seen) == 1 and seen[0].endswith("mine.udpvideo")


def test_torrents_and_links_still_go_to_downloads(win, app, files, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(win, "open_add_dialog", lambda t="", *a: asked.append(t))
    vp = here(win, app, "quick")
    link = QMimeData()
    link.setUrls([QUrl("https://example.org/a.mp4")])
    for m in (md(files / "film.torrent"), link):
        e = QDragEnterEvent(QPoint(9, 9), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
        e.ignore()
        vp.dragEnterEvent(e)
        assert not e.isAccepted()                                        # (… so the window behind it gets them)
        drop(win, m)
    assert len(asked) == 2 and not vp.quick.files


def test_elsewhere_a_video_still_plays(win, app, files, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(win, "open_file_in_app", lambda p, *a: opened.append(p))
    win.show_page("downloads")
    drop(win, md(files / "clip.mp4"))
    assert len(opened) == 1


def test_the_frame_comes_and_goes(win, app, files):  # noqa: F811
    vp = here(win, app, "quick")
    m = md(files / "clip.mp4")                                           # (kept: the event doesn't own it)
    e = QDragEnterEvent(QPoint(9, 9), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
    vp.dragEnterEvent(e)
    assert vp.drop_frame.isVisible() and vp.drop_frame.text == drops.WORDS["quick"] and vp.drop_frame.size() == vp.size()
    vp.dragLeaveEvent(QDragLeaveEvent())
    assert vp.drop_frame.isVisible() and until(lambda: not vp.drop_frame.isVisible(), app, 2)


# ------------------------------------------------------------------ made part of the job (his word, 30 Dec: "a good companion")
def test_logos_and_pages_become_pictures(files, tmp_path):
    for name, clear in (("logo.svg", True), ("logo.pdf", True)):
        made = vtake.pictures(str(files / name), str(tmp_path))
        assert len(made) == 1 and vtake.see_through(made[0]) == clear
        with Image.open(made[0]) as im:
            assert max(im.size) == vtake.LONG_SIDE and im.size[0] == 2 * im.size[1]
    pages = vtake.pictures(str(files / "talk.pdf"), str(tmp_path))
    assert len(pages) == 3 and not vtake.see_through(pages[0])           # (a page of text keeps its white paper)
    assert vtake.pictures(str(files / "talk.pdf"), str(tmp_path)) == pages


@pytest.fixture
def film(win, app, files):  # noqa: F811
    """The Editor with the clip on V1, cut: only its second 1 to 2 is there, from 0:03 on."""
    vp = here(win, app, "editor")
    ed = vp.editor
    ed.take_files([str(files / "clip.mp4")], place=(ed.project.tracks_of("video")[-1].id, 0.0))
    assert until(lambda: bool(ed.project.clips), app)
    yield vp
    ed.dirty = False


def test_a_logo_dropped_on_the_picture_lies_there(film, win, app, files):  # noqa: F811
    ed = film.editor
    cv = ed.monitor.canvas
    pump(app, 0.3)
    r = cv.frame_rect()
    pos = cv.mapTo(film, QPoint(int(r.left() + 0.8 * r.width()), int(r.top() + 0.2 * r.height())))
    m = md(files / "logo.svg")
    e = QDragEnterEvent(pos, Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
    film.dragEnterEvent(e)
    assert film.drop_frame.text == "Drop to put it on the video, just here"
    undo = len(ed.undo_stack)
    drop(film, m, (pos.x(), pos.y()))
    assert until(lambda: len(picture_clips(ed.project)) == 2, app)
    p = ed.project
    logo = next(c for c in p.clips if p.media_of(c).kind == "image")
    L = p.layer(logo, logo.start)
    assert p.media_of(logo).name == "logo.svg"
    assert abs(L.cx / p.width - 0.8) < 0.03 and abs(L.cy / p.height - 0.2) < 0.03 and 0.1 < logo.value("scale", 0) < 0.3
    assert logo.end == pytest.approx(p.duration(), abs=0.05) and ed.timeline.selected == {logo.id}
    ids = [t.id for t in p.tracks]
    assert ids.index(logo.track) < ids.index(next(c.track for c in picture_clips(p) if c is not logo))      # (over the video)
    assert len(ed.undo_stack) == undo + 1


def test_dropped_on_a_clip_it_goes_over_it(film, win, app, files):  # noqa: F811
    ed = film.editor
    v1 = picture_clips(ed.project)[0].track
    ed.take_files([str(files / "talk.pdf")], place=(v1, 0.0))
    assert until(lambda: len(picture_clips(ed.project)) == 4, app), ed.status.text()
    pages = [c for c in ed.project.clips if ed.project.media_of(c).kind == "image"]
    assert len({c.track for c in pages}) == 1 and pages[0].track != v1 and [c.start for c in pages] == [0.0, 5.0, 10.0]


def test_subtitles_become_captions_where_their_moment_is(film, win, app, files):  # noqa: F811
    ed = film.editor
    cid = picture_clips(ed.project)[0].id
    assert ed.apply(lambda p: p.split(1.0, [cid]))
    ed.apply(lambda p: p.delete([c.id for c in p.clips if c.start < 0.5]))
    ed.take_files([str(files / "clip.en.srt")])                          # (its first line belongs to the part that is gone)
    p = ed.project
    assert [t for _a, _b, t in p.subtitle_cues()] == ["World"]
    a, _b, _t = p.subtitle_cues()[0]
    clip = next(c for c in picture_clips(p) if p.media_of(c).kind == "video")
    assert a == pytest.approx(clip.start + 0.2, abs=0.05) and "1 caption from" in ed.status.text()
    ed.undo()
    assert not ed.project.subtitle_cues()


def test_a_colour_file_colours_the_video(film, win, app, files):  # noqa: F811
    ed = film.editor
    drop(film, md(files / "warm.cube"))
    assert picture_clips(ed.project)[0].grade["lut"].endswith("warm.cube") and not win.next_bar.isVisible()


def test_everything_at_once(win, app, files):  # noqa: F811
    """The video, its subtitles and a colour file in one drop: the subtitles wait for the video."""
    vp = here(win, app, "editor")
    ed = vp.editor
    ed.take_files([str(files / n) for n in ("clip.en.srt", "warm.cube", "clip.mp4")], place=(ed.project.tracks_of("video")[-1].id, 0.0))
    assert until(lambda: len(ed.project.subtitle_cues()) == 2, app)
    assert any(c.grade.get("lut") for c in ed.project.clips)
    ed.dirty = False


def test_a_picture_dropped_on_the_open_pdf_goes_on_the_page(win, app, files):  # noqa: F811
    win.show_page("pdf")
    page = win.page("pdf")
    ed = page.show_tool("edit")
    ed.open_path(str(files / "talk.pdf"))
    assert until(lambda: ed.session is not None, app)
    pump(app, 0.5)
    c = ed.view.canvas
    want = pymupdf.Point(200, 260)
    q = want * c.to_disp
    pos = c.mapTo(page, QPoint(round(q.x), round(q.y)))
    drop(page, md(files / "pic.jpg"), (pos.x(), pos.y()))
    assert until(lambda: len(ed.session.doc[0].get_images()) == 1, app)
    r = ed.session.doc[0].get_image_rects(ed.session.doc[0].get_images()[0][0])[0]
    assert abs((r.x0 + r.x1) / 2 - want.x) < 3 and abs((r.y0 + r.y1) / 2 - want.y) < 3 and len(ed.docs) == 1
    assert until(lambda: ed.sel is not None, app, 5)                     # (selected: resize it at once)
    drop(win, md(files / "logo.svg"))                                    # (beside the page: in the middle of it)
    assert until(lambda: len(ed.session.doc[0].get_images()) == 2, app) and win.current_page() == "pdf"
    drop(page, md(files / "logo.pdf"))                                   # (a PDF still opens beside it)
    assert until(lambda: len(ed.docs) == 2, app)
    drop(page, md(files / "clip.mp4"))
    assert win.current_page() == "pdf" and len(ed.docs) == 2 and win.next_bar.buttons[0].text() == "Play it"
    for d in ed.docs:
        d["session"].dirty = False


def test_subtitles_dropped_on_a_playing_film_do_not_end_it(win, app, files, monkeypatch):  # noqa: F811
    win.show_page("player")
    pl = win.page("player")
    subs, played = [], []
    monkeypatch.setattr(pl, "_add_sub_file", subs.append)
    monkeypatch.setattr(pl, "play_path", played.append)
    drop(pl, md(files / "clip.en.srt"))
    assert not played and "open its film first" in win.statusBar().currentMessage()
    pl.current = str(files / "clip.mp4")
    drop(pl, md(files / "clip.en.srt"))
    pump(app, 0.1)
    assert len(subs) == 1 and not played
    drop(pl, md(files / "talk.pdf"))
    assert not played and win.next_bar.buttons[0].text() == "Open the PDF"
    drop(pl, md(files / "song.mp3"))
    assert len(played) == 1
    pl.current = ""


def test_images_library_and_link_grabber(win, app, files, monkeypatch):  # noqa: F811
    win.show_page("images")
    im = win.page("images")
    drop(win, md(files / "pic.jpg"))
    assert win.current_page() == "images" and im.list.count() == 1
    im.show_enhance()
    opened = []
    monkeypatch.setattr(im.enhance_w, "open_path", opened.append)
    drop(win, md(files / "pic.jpg"))                                     # (in Enhance it is enhanced, not put in the list)
    assert len(opened) == 1 and im.stack.currentWidget() is im.enhance_w
    asked = []
    monkeypatch.setattr(win, "pdf_where", lambda: asked.append(1) or "")
    win.show_page("library")
    monkeypatch.setattr(win.page("library"), "open_path", opened.append)
    drop(win, md(files / "talk.pdf"))
    assert len(opened) == 2 and not asked and win.current_page() == "library"
    win.show_page("grabber")
    drop(win, md(files / "links.txt"))
    assert win.current_page() == "grabber" and len(win.grabber.links) == 2
