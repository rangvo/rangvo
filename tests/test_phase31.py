"""Phase 31: live ticks in Images, pictures of the results in Find Files (thumbnails / front pages, drawn safely),
a tidier results list with "Untick all", and the small mistakes found on the way."""
import io
import os
import struct
import threading
import time
import zlib

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import finder as fd  # noqa: E402
from tests.conftest import Handler  # noqa: E402


def wait(app, cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


def png_bytes(w=120, h=160, colour="red") -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(out, "PNG")
    return out.getvalue()


def pdf_bytes(pages=40, big=False) -> bytes:
    import pymupdf as fitz
    doc = fitz.open()
    for i in range(pages):
        p = doc.new_page()
        p.insert_text((72, 100), f"Page {i + 1} " + "lorem ipsum " * 40, fontsize=14)
        p.draw_rect(fitz.Rect(50, 300, 550, 700), color=(0, 0, 1), fill=(0.8, 0.8, 1))
    if big:                                                           # a large picture near the end (≈ 3 MB)
        from PIL import Image
        noise = io.BytesIO()
        Image.frombytes("RGB", (1000, 1000), os.urandom(3_000_000)).save(noise, "PNG", compress_level=0)
        doc[-1].insert_image(fitz.Rect(50, 50, 550, 550), stream=noise.getvalue())
    data = doc.tobytes(garbage=0, deflate=False)
    doc.close()
    return data


@pytest.fixture()
def public_local(monkeypatch):
    """The local test server stands in for a public website (127.0.0.1 is allowed in these tests only)."""
    real_ok = fd._ip_ok
    monkeypatch.setattr(fd, "_ip_ok", lambda ip: ip.startswith("127.") or real_ok(ip))
    monkeypatch.setattr(fd, "_BAD_HOSTS", __import__("re").compile(r"^$"))


# ------------------------------------------------------------------ Images: a live tick per file
def test_image_batch_reports_each_file(tmp_path):
    from PIL import Image
    from udp.images import ImageBatch, ImageOptions, run_batch
    good = []
    for i in range(3):
        p = tmp_path / f"p{i}.png"
        Image.new("RGB", (40, 30), "blue").save(p)
        good.append(str(p))
    bad = tmp_path / "broken.png"
    bad.write_bytes(b"not a picture")
    b = run_batch(ImageBatch(good + [str(bad)], ImageOptions(fmt="jpg", output_dir=str(tmp_path / "out"))))
    states = {}
    for path, state, detail in b.events:
        states.setdefault(path, []).append((state, detail))
    for p in good:
        assert states[p][0][0] == "working" and states[p][-1][0] == "ok" and states[p][-1][1].endswith(".jpg")
    assert states[str(bad)][-1][0] == "failed" and states[str(bad)][-1][1]


def test_images_page_ticks_files_off_as_they_finish(app, settings, tmp_path, monkeypatch):
    from PIL import Image
    from PySide6.QtCore import Qt
    from udp import images
    from udp.gui.images_page import ImagesPage
    long_name = "Sabiston Textbook of Surgery_ The Biological Basis of Modern Surgical Practice " * 1
    if os.name == "nt":
        long_name = long_name.rstrip()                    # (Windows can't keep a folder name's trailing space)
    long_dir = tmp_path / long_name
    long_dir.mkdir()
    paths = []
    for i in range(6):
        p = long_dir / f"page_{i:03d}.png"
        Image.new("RGB", (60, 40), "green").save(p)
        paths.append(str(p))
    (long_dir / "page_bad.png").write_bytes(b"broken")
    paths.append(str(long_dir / "page_bad.png"))
    gate = threading.Event()
    real = images.convert_file

    def slow(p, o):
        gate.wait(5)
        return real(p, o)
    monkeypatch.setattr(images, "convert_file", slow)
    page = ImagesPage(settings)
    page.resize(1100, 650)
    page.show()
    page.list.add_paths(paths)
    assert page.list.item(0).text() == paths[0]                      # the item still holds the full path
    page.out.setText(str(tmp_path / "out"))
    page._start()
    assert wait(app, lambda: page.list.item(0).data(Qt.UserRole) in ("waiting", "working"))
    assert page.list.locked and not page.start_btn.isEnabled()          # can't change the list while converting
    assert not page._list_btns[2].isEnabled()                          # (Remove)
    gate.set()
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.warning", lambda *a, **k: None)
    assert wait(app, lambda: page.start_btn.isEnabled(), 30)
    states = [page.list.item(i).data(Qt.UserRole) for i in range(page.list.count())]
    assert states.count("ok") == 6 and states.count("failed") == 1
    bad = page.list.item(6)
    assert "Failed" in bad.toolTip() and not page.list.locked
    assert page.list.item(0).data(Qt.UserRole + 1).endswith(".jpg")     # double-click shows the result
    assert "6 of 7 converted" in page.status.text() and "1 failed" in page.status.text()
    assert page.quality.suffix() == " %"                               # (it said "90 % quality" next to "Quality")
    page.close()


def test_stopped_images_say_so(app, settings, tmp_path, monkeypatch):
    from PIL import Image
    from PySide6.QtCore import Qt
    from udp import images
    from udp.gui.images_page import ImagesPage
    paths = []
    for i in range(12):
        p = tmp_path / f"s{i}.png"
        Image.new("RGB", (30, 30), "red").save(p)
        paths.append(str(p))
    page = ImagesPage(settings)
    real = images.convert_file

    def slow(p, o):
        time.sleep(0.15)
        page._stop.set()                                              # "Stop" pressed during the first files
        return real(p, o)
    monkeypatch.setattr(images, "convert_file", slow)
    page.list.add_paths(paths)
    page.out.setText(str(tmp_path / "o"))
    page._start()
    assert wait(app, lambda: page.start_btn.isEnabled(), 30)
    states = [page.list.item(i).data(Qt.UserRole) for i in range(page.list.count())]
    assert "skipped" in states and "stopped" in page.status.text()
    page.close()


def test_file_lists_show_names_first(app):
    from PySide6.QtWidgets import QListWidget
    from udp.gui import pathlist
    lst = QListWidget()
    pathlist.setup(lst)
    path = "C:/Users/me/Desktop/Sabiston Textbook of Surgery_ The Biological Basis of Mo/page_0001.jpg"
    lst.addItem(pathlist.make_item(path))
    assert lst.item(0).text() == path and lst.item(0).toolTip() == path
    assert isinstance(lst.itemDelegate(), pathlist.PathDelegate)
    lst.resize(400, 200)
    lst.show()
    lst.grab()                                                        # (paints without errors)


# ------------------------------------------------------------------ pictures, drawn safely
def test_picture_to_small_png():
    from PIL import Image
    from udp import thumbs
    out = thumbs.image_png(png_bytes(1600, 2400))
    im = Image.open(io.BytesIO(out))
    assert im.format == "PNG" and max(im.size) <= thumbs.MAX_SIDE


def test_picture_bomb_is_refused():
    from udp import thumbs
    raw = bytearray(png_bytes(1, 1))                                  # a tiny PNG that claims to be 30000 × 30000
    raw[16:24] = struct.pack(">II", 30000, 30000)
    raw[29:33] = struct.pack(">I", zlib.crc32(bytes(raw[12:29])) & 0xFFFFFFFF)
    with pytest.raises(Exception):
        thumbs.image_png(bytes(raw))


def test_front_page_of_a_partly_downloaded_pdf(tmp_path):
    from udp import pdf_jobs
    data = pdf_bytes(40)
    part = tmp_path / "part.pdf"
    part.write_bytes(data[: len(data) // 3])                          # only the start of the file, like a preview
    out = tmp_path / "p.png"
    info = pdf_jobs.run("first_page", timeout=60, path=str(part), out=str(out), kind="pdf")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" and info["pages"] >= 1


def test_a_broken_file_only_fails_the_helper(tmp_path):
    from udp import pdf_jobs
    from udp.pdf_tools import PdfError
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"%PDF-1.7\n" + os.urandom(5000))
    with pytest.raises(PdfError):
        pdf_jobs.run("first_page", timeout=60, path=str(junk), out=str(tmp_path / "x.png"), kind="pdf")
    with pytest.raises(PdfError):
        pdf_jobs.run("first_page", timeout=60, path=str(junk), out=str(tmp_path / "x.png"), kind="exe")


def test_previews_from_the_web(server, public_local):
    big_pdf = pdf_bytes(30, big=True)
    small_pdf = pdf_bytes(30)
    Handler.static["/p/cover.png"] = (png_bytes(200, 300), "image/png")
    Handler.static["/p/photo.jpg"] = (png_bytes(800, 600), "image/jpeg")    # (a PNG named .jpg: "mismatch")
    Handler.static["/p/real.png"] = (png_bytes(800, 600, "blue"), "image/png")
    Handler.static["/p/book.pdf"] = (big_pdf, "application/pdf")
    Handler.static["/p/small.pdf"] = (small_pdf, "application/pdf")
    Handler.static["/p/login.pdf"] = (b"<!doctype html><html>Please log in</html>", "text/html")

    def found(path, ext, **kw):
        return fd.Found(title="t", url=server + path, name="x" + ext, ext=ext, source="Test", **kw)
    png, what = fd.preview(found("/p/book.pdf", ".pdf", thumb=server + "/p/cover.png"))
    assert png[:4] == b"\x89PNG" and what == "picture from Test"
    png, what = fd.preview(found("/p/real.png", ".png"))
    assert png and what == "the picture itself"
    assert fd.preview(found("/p/photo.jpg", ".jpg"))[0] is None              # not what it claims to be
    before = len(Handler.requests)
    png, what = fd.preview(found("/p/book.pdf", ".pdf"))
    assert png[:4] == b"\x89PNG" and what.startswith("page 1")
    asked = [r for r in Handler.requests[before:] if r["path"] == "/p/book.pdf"]
    assert asked and asked[-1]["range"] == f"bytes=0-{fd.PREVIEW_PDF_PART - 1}"     # only the start was fetched
    assert len(big_pdf) > fd.PREVIEW_PDF_PART
    assert "from the start" in what
    png, what = fd.preview(found("/p/small.pdf", ".pdf"))
    assert png[:4] == b"\x89PNG" and what == "page 1 of 30"                 # a small PDF: all of it
    png, what = fd.preview(found("/p/login.pdf", ".pdf"))
    assert png is None and "web page" in what
    assert fd.preview(found("/p/x.mp3", ".mp3")) == (None, "")               # no preview for sound: a type icon
    assert fd.preview_kind(found("/p/huge.epub", ".epub", size=fd.PREVIEW_BOOK + 1)) == ""


def test_previews_never_reach_the_home_network(monkeypatch):
    f = fd.Found(title="t", url="https://files.example.org/a.pdf", name="a.pdf", ext=".pdf", source="T",
                 thumb="https://0x7f.0.0.1/cover.png")
    monkeypatch.setattr("socket.getaddrinfo", lambda h, *a, **k: [(2, 1, 6, "", ("192.168.1.1", 0))])
    with pytest.raises(Exception):                                     # refused – not fetched
        fd.preview(f)


# ------------------------------------------------------------------ the sources give pictures; IA's working files go
def test_internet_archive_keeps_the_book_not_its_working_files():
    meta = {"metadata": {"title": "Sabiston"}, "files": [
        {"name": "sabiston_jp2.zip", "format": "Single Page Processed JP2 ZIP", "size": str(2_300_000_000)},
        {"name": "sabiston_hocr.html", "format": "hOCR", "size": str(320_000_000)},
        {"name": "sabiston_djvu.xml", "format": "Djvu XML", "size": "90000000"},
        {"name": "sabiston.epub", "format": "EPUB", "size": "30000000"},
        {"name": "sabiston.pdf", "format": "Text PDF", "size": "500000000"},
        {"name": "sabiston_page_numbers.json", "format": "Page Numbers JSON", "size": "100000"}]}

    class FakeNet:
        def json(self, url, params=None):
            return meta
    got = fd._ia_files(FakeNet(), "sabiston-22", "Sabiston", "", "2025", "", None)
    assert [f.ext for f in got] == [".pdf", ".epub"]
    assert got[0].thumb == "https://archive.org/services/img/sabiston-22"
    assert got[0].licence.startswith("not stated")


def test_sources_give_thumbnails(monkeypatch):
    from tests.test_phase29 import COMMONS, GUTENDEX, OPENVERSE
    commons = {"query": {"pages": [dict(COMMONS["query"]["pages"][0])]}}
    commons["query"]["pages"][0]["imageinfo"] = [dict(commons["query"]["pages"][0]["imageinfo"][0],
                                                      thumburl="https://upload.wikimedia.org/thumb/Taj.jpg/320px.jpg")]
    ov = {"results": [dict(OPENVERSE["results"][0], thumbnail="https://api.openverse.org/v1/audio/1/thumb/")]}
    gd = {"results": [dict(GUTENDEX["results"][0])]}
    gd["results"][0]["formats"] = dict(gd["results"][0]["formats"],
                                       **{"image/jpeg": "https://www.gutenberg.org/cache/epub/7164/pg7164.cover.medium.jpg"})

    class FakeNet:
        def json(self, url, params=None):
            return {"commons": commons, "openverse": ov, "gutendex": gd}[next(k for k in ("commons", "openverse",
                                                                                         "gutendex") if k in url)]
    assert fd._commons(FakeNet(), "taj", "any", None, 10)[0].thumb.endswith("320px.jpg")
    assert fd._openverse(FakeNet(), "rain", "audio", None, 10)[0].thumb.startswith("https://api.openverse.org")
    assert fd._gutenberg(FakeNet(), "gitanjali", "any", None, 10)[0].thumb.endswith("cover.medium.jpg")


def test_search_drops_unsafe_thumbnails(monkeypatch):
    def fake(net, q, kind, exts, limit):
        return [fd.Found(title="Good book", url="https://a.example.org/b.pdf", name="b.pdf", ext=".pdf", source="X",
                         thumb="http://192.168.1.1/admin.png"),
                fd.Found(title="Good book two", url="https://a.example.org/c.pdf", name="c.pdf", ext=".pdf",
                         source="X", thumb="http://covers.example.org/c.jpg")]
    monkeypatch.setitem(fd.SOURCES, "archive", ("Internet Archive", fake, ""))
    res = fd.search("good book", "any", ["archive"])
    assert res.files[0].thumb == "" and res.files[1].thumb == "https://covers.example.org/c.jpg"
    assert fd.summary(res, 2).startswith("2 good matches") and "Internet Archive: 2" in fd.problems_text(res)


# ------------------------------------------------------------------ the page
def _results():
    fs = [fd.Found(title=f"Sabiston Textbook of Surgery {i}", url=f"https://ex.org/{i}.pdf", name=f"{i}.pdf",
                   ext=".pdf", source="Internet Archive", author="Townsend", year="2017", match=1.0)
          for i in range(4)]
    fs.append(fd.Found(title="Sabiston setup", url="https://ex.org/setup.exe", name="setup.exe", ext=".exe",
                       source="X", risky=True, match=0.7))
    return fd.SearchResult(files=fs, counts={"Internet Archive": 4, "X": 1},
                           problems={"OAPEN": "refused (403)"}, seconds=1.2, query="sabiston")


def test_page_ticks_unticks_and_previews(app, settings, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap
    from udp.gui.finder_page import C_TICK, C_TITLE, FinderPage
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = True
    asked = []

    def fake_preview(f, s=None, stop=None):
        asked.append(f.url)
        return png_bytes(90, 120, "orange"), "page 1 of 900"
    monkeypatch.setattr(fd, "preview", fake_preview)
    page = FinderPage(object(), settings)
    page.resize(1300, 760)
    page.show()
    page.res = _results()
    page._fill()
    t = page.table
    assert page.all_b.text() == "Tick all"
    page.all_b.click()
    ticked = [t.item(r, C_TICK).checkState() == Qt.Checked for r in range(t.rowCount())]
    assert ticked == [True, True, True, True, False]                  # the program isn't ticked in bulk
    assert page.all_b.text() == "Untick all" and "(4)" in page.dl_b.text()
    page.all_b.click()                                                # one click unticks everything
    assert not page._ticked() and page.all_b.text() == "Tick all" and not page.dl_b.isEnabled()
    t.horizontalHeader().sectionClicked.emit(C_TICK)                  # the tick column's header does the same
    assert len(page._ticked()) == 4
    t.horizontalHeader().sectionClicked.emit(C_TICK)
    assert not page._ticked()
    t.setCurrentCell(1, C_TITLE)
    page._tick_selected()                                             # Space
    assert [f.url for f in page._ticked()] == ["https://ex.org/1.pdf"]
    page._tick_selected()
    assert not page._ticked()
    assert wait(app, lambda: len(asked) == 4 and not page._loading)  # every result got a picture (not the .exe)
    pm = t.item(0, C_TITLE).data(Qt.DecorationRole)
    assert isinstance(pm, QPixmap) and not pm.isNull()
    assert page.panel.f is page.files[1] and page.panel.what.text() == "page 1 of 900"
    assert not page.panel.pic.pixmap().isNull()
    assert page.panel.fields["Author"].text() == "Townsend"
    assert page.status.text().startswith("5 good matches") and "1 didn't answer" in page.details_b.text()
    assert page.panel.title.textFormat() == Qt.PlainText
    page.grab()
    page.close()


def test_pictures_only_for_the_selected_result_when_switched_off(app, settings, monkeypatch):
    from udp.gui.finder_page import C_TITLE, FinderPage
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = False
    asked = []
    monkeypatch.setattr(fd, "preview", lambda f, s=None, stop=None: (asked.append(f.url), (None, "none"))[1])
    page = FinderPage(object(), settings)
    page.res = _results()
    page._fill()
    assert wait(app, lambda: asked == ["https://ex.org/0.pdf"])      # only the selected one
    page.table.setCurrentCell(2, C_TITLE)
    assert wait(app, lambda: asked[-1] == "https://ex.org/2.pdf") and len(asked) == 2
    page.close()


def test_downloaded_results_are_unticked(app, settings, monkeypatch):
    from PySide6.QtCore import Qt
    from udp.gui.finder_page import C_TICK, FinderPage
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = False
    monkeypatch.setattr(fd, "preview", lambda f, s=None, stop=None: (None, ""))
    monkeypatch.setattr(fd, "check", lambda f, s=None: ("ok", "", None, ""))

    class M:
        added = []

        def add(self, url, **kw):
            self.added.append(url)
    m = M()
    page = FinderPage(m, settings)
    page.res = _results()
    page._fill()
    page._tick_all(True)
    page.download()
    assert wait(app, lambda: "Added 4" in page.status.text())
    assert len(m.added) == 4 and not page._ticked()                 # pressing again won't add them twice
    page.table.item(0, C_TICK).setCheckState(Qt.Checked)
    assert page.all_b.text() == "Untick all"
    page.close()


def test_delete_key_takes_files_off_the_list(app, settings, tmp_path):
    from PIL import Image
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from udp.gui.images_page import ImagesPage
    p = tmp_path / "a.png"
    Image.new("RGB", (10, 10)).save(p)
    page = ImagesPage(settings)
    page.list.add_paths([str(p)])
    page.list.item(0).setSelected(True)
    page.list.locked = True
    page.list.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    assert page.list.count() == 1                                   # not while converting
    page.list.locked = False
    page.list.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    assert page.list.count() == 0
    page.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a
