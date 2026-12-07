"""Phase 64: the Player continues where you stopped, loops a part (A-B) and keeps bookmarks per file; the Reader
opens Word (.docx – with its pictures, reflowable) and DjVu books (through the free DjVuLibre, with the book's text
layer so search works) – and says plainly what to install when a program is missing."""
import os
import shutil
import subprocess
import threading
import time

import pytest

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


# ================================================================== the Player's memory
def test_where_you_stopped_and_bookmarks_are_kept(tmp_path):
    from udp import player_memory as pm
    m = pm.PlayerMemory(tmp_path / "mem.json")
    film = str(tmp_path / "Film.mkv")
    m.remember(film, 600, 5400, "Film")
    assert m.resume_pos(film) == 600
    m.remember(str(tmp_path / "clip.mp4"), 30, 45)                 # under a minute: never remembered
    assert m.resume_pos(str(tmp_path / "clip.mp4")) is None
    m.remember(film, 8, 5400)                                       # stopped at the start: from 0 next time
    assert m.resume_pos(film) is None
    m.remember(film, 1200, 5400)
    m.remember(film, 5390, 5400)                                    # near the end (finished): from 0
    assert m.resume_pos(film) is None
    m.remember(film, 1200, 5400)
    assert m.add_bookmark(film, 300.5, "Opening") == 0
    assert m.add_bookmark(film, 100, "") == 0 and m.add_bookmark(film, 300.9, "Song") == 1   # (replaced)
    assert m.bookmarks(film) == [(100.0, ""), (300.9, "Song")]
    m.rename_bookmark(film, 0, "Titles")
    assert m.next_bookmark(film, 50, 1) == 100 and m.next_bookmark(film, 100, 1) == 300.9
    assert m.next_bookmark(film, 300.9, 1) is None and m.next_bookmark(film, 300.9, -1) == 100
    assert m.save()
    again = pm.PlayerMemory(tmp_path / "mem.json")                  # kept on disk
    assert again.resume_pos(film) == 1200 and again.bookmarks(film)[0] == (100.0, "Titles")
    again.remove_bookmark(film, 0)
    assert again.clear_positions() == 1 and again.resume_pos(film) is None
    assert again.bookmarks(film) == [(300.9, "Song")]                  # bookmarks stay
    assert pm.key_for("https://a.org/v") == "https://a.org/v"
    (tmp_path / "bad.json").write_text("{broken")
    assert pm.PlayerMemory(tmp_path / "bad.json").data == {}          # a damaged file: starts empty
    for i in range(pm.MAX_ENTRIES + 20):                              # the oldest go, never one with bookmarks
        m.remember(str(tmp_path / f"v{i}.mp4"), 100, 1000)
    assert len(m.data) <= pm.MAX_ENTRIES and m.bookmarks(film)


def test_the_new_keys_are_in_the_key_map():
    from udp import player_keys as pk
    km = pk.keymap({})
    assert km["ab_loop"] == ["L"] and km["bookmark_add"] == ["Ctrl+B"] and not pk.conflicts(km)
    assert pk.mpv_bindings(km)["l"] == "ab_loop"


# ================================================================== the Player itself (mpv, headless)
@pytest.fixture(scope="module")
def long_video(tmp_path_factory):
    from udp.tools import ffmpeg_exe
    out = tmp_path_factory.mktemp("p64") / "lecture.mkv"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=22050", "-t", "75", "-c:v", "libx264",
                    "-preset", "ultrafast", "-g", "10", "-c:a", "aac", "-shortest", str(out)], check=True)
    return str(out)


def _player(settings):
    from udp.gui.player_page import PlayerPage
    pl = PlayerPage(settings)
    if not pl.engine.full:
        pl.shutdown()
        pytest.skip("the full player engine (mpv) isn't here")
    pl.resize(1200, 700)
    pl.show()
    return pl


def _pos(pl):
    return pl.engine.state()["pos"]


# (seeks wait up to 40 s: a busy machine – the full run – can be slow to seek)
def test_the_player_continues_where_you_stopped(app, settings, long_video, monkeypatch, tmp_path):  # noqa: F811
    from udp import player_memory as pm
    monkeypatch.setattr(pm, "_shared", {})
    pl = _player(settings)
    try:
        pl.play_path(long_video)
        assert wait(app, lambda: pl.engine.state()["dur"] > 70, 20)
        assert not pl.resume_row.isVisible()                       # the first time: from the beginning
        pl._seek_abs(40)
        assert wait(app, lambda: _pos(pl) >= 40, 40)
        pl.stop()
        assert 39 <= pl.memory.resume_pos(long_video) <= 46
        pl.play_path(long_video)
        assert wait(app, lambda: _pos(pl) >= 39, 40)               # it continues there
        assert pl.resume_row.isVisible() and "Continuing where you stopped" in pl.resume_l.text()
        pl.restart_b.click()                                       # … or starts over
        assert wait(app, lambda: _pos(pl) < 5, 10)
        assert pl.memory.resume_pos(long_video) is None and not pl.resume_row.isVisible()
        settings.player_resume = False                             # switched off in Settings: always from 0
        pl._seek_abs(50)
        assert wait(app, lambda: _pos(pl) >= 50, 40)
        pl.stop()
        pl.play_path(long_video)
        assert wait(app, lambda: pl.engine.state()["dur"] > 70, 15)
        pump(app, 0.5)
        assert _pos(pl) < 10 and not pl.resume_row.isVisible()
    finally:
        pl.shutdown()
    assert os.path.isfile(pm.shared().path)                        # kept on disk when the Player closes


def test_a_b_loop_and_bookmarks(app, settings, long_video, monkeypatch):  # noqa: F811
    from udp import player_memory as pm
    monkeypatch.setattr(pm, "_shared", {})
    settings.player_resume = False
    pl = _player(settings)
    try:
        pl.play_path(long_video)
        assert wait(app, lambda: pl.engine.state()["dur"] > 70, 20)
        pl._seek_abs(10)
        assert wait(app, lambda: _pos(pl) >= 10, 40)
        pl.engine.pause()
        pump(app, 0.3)
        pl.do_action("ab_loop")                                    # L: the start
        a = pl.ab[0]
        assert a is not None and pl.ab[1] is None and pl.ab_b.isChecked()
        pl._seek_abs(a + 2)
        assert wait(app, lambda: _pos(pl) >= a + 1.9, 10)
        pl.do_action("ab_loop")                                    # L: the end – it repeats
        b = pl.ab[1]
        assert b and abs(b - a - 2) < 0.6 and "–" in pl.ab_b.text()
        assert abs(float(pl.engine._get("ab-loop-a", 0)) - a) < 0.01
        pl.engine.play()
        seen = []
        end = time.time() + 5
        while time.time() < end:
            pump(app, 0.1)
            seen.append(_pos(pl))
        assert max(seen) <= b + 0.6 and min(seen) >= a - 0.6     # stayed inside the loop for 5 s
        pl.do_action("ab_loop")                                    # L again: off
        assert pl.ab == [None, None] and pl.ab_b.text() == "A-B"
        assert str(pl.engine._get("ab-loop-a", "no")) in ("no", "None")
        # bookmarks
        pl._seek_abs(20)
        assert wait(app, lambda: _pos(pl) >= 20, 40)
        pl.do_action("bookmark_add")
        pl._seek_abs(50)
        assert wait(app, lambda: _pos(pl) >= 50, 40)
        pl.add_bookmark()
        assert pl.marks_list.count() == 2 and pl.marks_list.item(0).text().startswith("0:20")
        pl.do_action("bookmark_prev")
        assert wait(app, lambda: 19 <= _pos(pl) < 25, 10)
        pl.do_action("bookmark_next")
        assert wait(app, lambda: 49 <= _pos(pl) < 55, 10)
        monkeypatch.setattr("PySide6.QtWidgets.QInputDialog.getText", lambda *a, **k: ("The proof", True))
        pl.marks_list.setCurrentRow(1)
        pl._rename_bookmark()
        assert "The proof" in pl.marks_list.item(1).text()
        pl.marks_list.setCurrentRow(0)
        pl._remove_bookmark()
        assert pl.marks_list.count() == 1
        pl.stop()                                                   # nothing playing: the buttons rest
        assert not pl._marks_buttons[0].isEnabled() and pl.marks_list.count() == 0
        pl.play_path(long_video)
        assert wait(app, lambda: pl.marks_list.count() == 1, 10)    # this file's bookmarks come back
    finally:
        pl.shutdown()


def test_settings_turns_resume_off_and_forgets(app, settings, monkeypatch, tmp_path):  # noqa: F811
    from udp import player_memory as pm
    from udp.gui.settings_dialog import SettingsDialog
    monkeypatch.setattr(pm, "_shared", {})
    pm.shared().remember(str(tmp_path / "f.mkv"), 300, 3000)
    dlg = SettingsDialog(settings)
    assert dlg.resume.isChecked()
    dlg.resume.setChecked(False)
    from PySide6.QtWidgets import QPushButton
    btn = next(b for b in dlg.findChildren(QPushButton) if b.text().startswith("Forget where I stopped"))
    btn.click()
    assert pm.shared().resume_pos(str(tmp_path / "f.mkv")) is None and btn.text() == "Forgotten (1)"
    dlg._save()
    assert dlg.result_settings().player_resume is False
    dlg.close()


# ================================================================== the Reader: Word files
def _docx(path, pictures=True):
    import docx
    from docx.shared import Inches
    from PIL import Image
    d = docx.Document()
    d.core_properties.title, d.core_properties.author = "Gita notes", "Tanmoy"
    d.add_heading("Chapter 1", 1)
    p = d.add_paragraph("A ")
    p.add_run("bold").bold = True
    p.add_run(" and ")
    p.add_run("italic").italic = True
    p.add_run(" word.")
    d.add_paragraph("First point", style="List Bullet")
    d.add_paragraph("Second point", style="List Bullet")
    if pictures:
        img = os.path.join(os.path.dirname(path), "pic.png")
        Image.new("RGB", (200, 100), (200, 30, 30)).save(img)
        d.add_picture(img, width=Inches(2))
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(1, 1).text = "Name", "18"
    d.add_paragraph("বাংলা লেখা")
    d.save(path)
    return path


def test_word_files_open_with_pictures_and_reflow(settings, tmp_path):
    import pymupdf
    from udp import reader_core as rc
    from udp import reader_formats as rf
    from udp.library import Library
    path = _docx(str(tmp_path / "notes.docx"))
    html = open(rf.prepare(path), encoding="utf-8").read()
    for bit in ("<h1>Chapter 1</h1>", "<b>bold</b>", "<i>italic</i>", "<ul><li>First point</li><li>Second point</li>"
                "</ul>", "<table>", "<td><p>Name</p></td>", "data:image/png;base64,", "বাংলা লেখা"):
        assert bit in html, bit
    assert rf.cached(path) and rf.readable_path(path).endswith(".html")
    d = rc.open_document(path, font_size=11)
    assert d.reflowable and not d.is_pdf and d.page_count >= 1
    page = d.doc[0]
    assert any(b["type"] == 1 for b in page.get_text("dict")["blocks"])          # the picture is there
    n11 = d.page_count
    rc.relayout(d, 30)
    assert d.page_count > n11                                                      # bigger letters: more pages
    d.close()
    lib = Library(tmp_path / "lib.db")
    b = lib.add(path)
    assert b.title == "Gita notes" and b.author == "Tanmoy"
    (tmp_path / "f").mkdir()
    shutil.copy(path, tmp_path / "f" / "letter.docx")
    assert lib.add_folder(str(tmp_path / "f")) == []                               # not from folder scans
    # a file that is no Word file inside
    bad = tmp_path / "bad.docx"
    bad.write_text("not a document")
    with pytest.raises(rc.UnsupportedFormat):
        rc.open_document(str(bad))
    # a changed file gets a new conversion
    old = rf.target(path)
    time.sleep(0.01)
    _docx(path, pictures=False)
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert rf.target(path) != old and not rf.cached(path)
    assert pymupdf  # (imported for the test's own checks)


def test_doc_odt_rtf_need_office(settings, tmp_path, monkeypatch):
    from udp import pdf_convert as pcv
    from udp import reader_core as rc
    from udp import reader_formats as rf
    monkeypatch.setattr(pcv, "office_app", lambda: "")
    f = tmp_path / "old.doc"
    f.write_bytes(b"\xd0\xcf\x11\xe0 fake")
    with pytest.raises(rf.NeedsProgram) as e:
        rc.open_document(str(f))
    assert e.value.program == "LibreOffice" and ".docx files open without them" in str(e.value)
    assert rf.install_command(e.value.winget)[:3] == ["winget", "install", "--id"]
    with pytest.raises(ValueError):
        rf.install_command("x; rm -rf")


# ================================================================== the Reader: DjVu
needs_djvulibre = pytest.mark.skipif(not shutil.which("ddjvu") and not os.environ.get("UDP_DJVULIBRE"),
                                     reason="DjVuLibre isn't installed here")


def _djvu(folder, pages=3):
    """A DjVu book made with DjVuLibre's own tools, with a text layer on page 1."""
    from PIL import Image, ImageDraw
    parts = []
    for i in range(1, pages + 1):
        im = Image.new("RGB", (1200, 1600), "white")
        ImageDraw.Draw(im).rectangle((100, 200, 1100, 260), fill="black")
        ppm = os.path.join(folder, f"p{i}.ppm")
        im.save(ppm)
        out = os.path.join(folder, f"p{i}.djvu")
        subprocess.run(["c44", ppm, out], check=True, capture_output=True)
        parts.append(out)
    book = os.path.join(folder, "book.djvu")
    subprocess.run(["djvm", "-c", book] + parts, check=True, capture_output=True)
    txt = os.path.join(folder, "t.txt")
    with open(txt, "w", encoding="utf-8") as fh:
        fh.write('(page 0 0 1200 1600 (line 100 1340 900 1400 (word 100 1340 300 1400 "Page") '
                 '(word 400 1340 700 1400 "Bhagavad") (word 720 1340 900 1400 "গীতা")))')
    subprocess.run(["djvused", book, "-e", f"select 1; set-txt {txt}", "-s"], check=True, capture_output=True)
    return book


@needs_djvulibre
def test_djvu_books_open_with_their_text(settings, tmp_path):
    from udp import reader_core as rc
    from udp import reader_formats as rf
    from udp.library import Library
    book = _djvu(str(tmp_path), pages=25)                          # more than one batch of pages
    assert rf.djvu_pages(book) == 25 and rf.metadata(book)["pages"] == 25
    layers = rf.djvu_text(book)
    assert layers[0][2][2][4] == "গীতা"
    steps = []
    out = rf.prepare(book, progress=lambda a, b: steps.append((a, b)))
    assert steps == [(20, 25), (25, 25)]
    d = rc.open_document(book)
    assert d.page_count == 25 and not d.is_pdf and not d.reflowable
    hits = d.doc[0].search_for("Bhagavad")
    assert hits and 280 < hits[0].x0 < 300                          # where the word stands on the page
    assert d.doc[0].search_for("গীতা")
    d.close()
    assert rf.cached(book) == out
    lib = Library(tmp_path / "lib.db")
    folder = tmp_path / "shelf"
    folder.mkdir()
    shutil.copy(book, folder / "Gita.djvu")
    added = lib.add_folder(str(folder))
    assert len(added) == 1 and added[0].pages == 25                 # DjVu books do come from folder scans
    stop = threading.Event()
    stop.set()
    book2 = str(folder / "Gita.djvu")
    with pytest.raises(InterruptedError):
        rf.prepare(book2, stop=stop)
    assert not rf.cached(book2) and not [p for p in os.listdir(rf.cache_dir()) if p.endswith(".part")]


def test_djvu_without_djvulibre_says_what_to_install(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import reader_core as rc
    from udp import reader_formats as rf
    monkeypatch.setattr(rf, "djvulibre", lambda tool="ddjvu": "")
    f = tmp_path / "x.djvu"
    f.write_bytes(b"AT&TFORM fake")
    with pytest.raises(rf.NeedsProgram) as e:
        rc.open_document(str(f))
    assert e.value.program == "DjVuLibre" and e.value.winget == "DjVuLibre.DjView"
    with pytest.raises(rc.UnsupportedFormat):
        rc.open_document(str(f), convert=False)                     # the cover: never converts on the way
    # the Library: the offer to install it (Windows asks you to agree in its own window)
    from udp.gui.library_page import LibraryPage
    page = LibraryPage(settings)
    b = page.lib.add(str(f))
    shown, started = [], []
    monkeypatch.setattr(rf, "start_install", lambda pkg: started.append(pkg) or True)

    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "exec", lambda box: (shown.append(box.text()),
                                                           setattr(box, "_clicked", box.buttons()[0]))[0] and 0)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None))
    page.open_book(b.id)
    assert wait(app, lambda: shown, 10)
    assert "DjVuLibre" in shown[0] and started == ["DjVuLibre.DjView"]
    assert page.stack.currentWidget() is not page.reader
    page.close()


@needs_djvulibre
def test_the_library_converts_in_the_background_then_opens(app, settings, tmp_path):  # noqa: F811
    from udp.gui.library_page import LibraryPage
    book = _djvu(str(tmp_path), pages=3)
    page = LibraryPage(settings)
    page.resize(1200, 800)
    page.show()
    b = page.lib.add(book)
    page.open_book(b.id)
    assert wait(app, lambda: page.stack.currentWidget() is page.reader, 30)
    assert page.reader.doc is not None and page.reader.doc.page_count == 3
    page.reader.close_book()
    page.close()
