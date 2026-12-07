"""Phase 44 – the two format gaps: an e-book converter (EPUB / PDF / TXT, Kindle via Calibre) and audio tags &
cover art. These run the REAL tools: MuPDF converts real books (also through the helper process) and the bundled
FFmpeg re-tags real audio files of every supported format. Only Calibre (not installed here) is stood in for."""
import base64
import io
import os
import subprocess
import time
import types
import zipfile

import pytest

from udp import audio_tags as at
from udp import ebook_convert as ec
from udp.tools import ffmpeg_exe


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _png(color=(200, 30, 30), size=(60, 40)) -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


def _epub(path):
    def ch(t, body):
        return (f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head>'
                f'<title>{t}</title></head><body><h1>{t}</h1>{body}</body></html>')
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="u">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="u">x</dc:identifier>'
           '<dc:title>Test Book</dc:title><dc:creator>Jane Roe</dc:creator><dc:language>en</dc:language></metadata>'
           '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
           '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/>'
           '<item id="im" href="red.png" media-type="image/png"/></manifest>'
           '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
    nav = ('<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
           '<body><nav epub:type="toc"><ol><li><a href="c1.xhtml">Chapter One</a></li>'
           '<li><a href="c2.xhtml">Chapter Two</a></li></ol></nav></body></html>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:'
                   'tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/c.opf" '
                   'media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/c.opf", opf)
        z.writestr("OEBPS/nav.xhtml", nav)
        z.writestr("OEBPS/c1.xhtml", ch("Chapter One", "<p>" + "Hello world. " * 200 + '</p><p><img src="red.png"/></p>'))
        z.writestr("OEBPS/c2.xhtml", ch("Chapter Two", "<p>" + "Second part text. " * 150 + "</p>"))
        z.writestr("OEBPS/red.png", _png())
    return str(path)


def _fb2(path):
    img = base64.b64encode(_png((20, 120, 200), (80, 50))).decode()
    xml = ('<?xml version="1.0" encoding="utf-8"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
           'xmlns:l="http://www.w3.org/1999/xlink"><description><title-info><author><first-name>Rabindranath'
           '</first-name><last-name>Tagore</last-name></author><book-title>Gitanjali Test</book-title><lang>en</lang>'
           '</title-info></description><body>'
           f'<section><title><p>First Song</p></title><p>{"Light, my light. " * 40}</p><image l:href="#pic"/></section>'
           f'<section><title><p>Second Song</p></title><p>{"Where the mind is without fear. " * 40}</p></section>'
           f'</body><binary id="pic" content-type="image/png">{img}</binary></FictionBook>')
    path.write_text(xml, encoding="utf-8")
    return str(path)


def _xhtml_ok(epub_path):
    import lxml.etree as et
    with zipfile.ZipFile(epub_path) as z:
        names = z.namelist()
        assert names[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        for n in names:
            if n.endswith(".xhtml"):
                et.fromstring(z.read(n))                     # every page must be well-formed XML
        return z, names


# ================================================================== e-book converter
def test_epub_to_pdf_keeps_metadata_and_outline(tmp_path):
    import pymupdf
    src = _epub(tmp_path / "b.epub")
    r = ec.convert(src, str(tmp_path / "b.pdf"), "pdf", page_size="a5", font_size=11)
    d = pymupdf.open(r["out"])
    assert d.page_count >= 2 and d.metadata["title"] == "Test Book" and d.metadata["author"] == "Jane Roe"
    assert [t[1] for t in d.get_toc()] == ["Chapter One", "Chapter Two"]
    bigger = ec.convert(src, str(tmp_path / "big.pdf"), "pdf", page_size="a5", font_size=20)
    assert pymupdf.open(bigger["out"]).page_count > d.page_count           # larger text → more pages


def test_epub_to_txt(tmp_path):
    out = ec.convert(_epub(tmp_path / "b.epub"), str(tmp_path / "b.txt"), "txt")["out"]
    text = open(out, encoding="utf-8").read()
    assert text.startswith("Chapter One") and "Second part text." in text


def test_fb2_to_epub_has_real_chapters_pictures_cover_and_author(tmp_path):
    import pymupdf
    r = ec.convert(_fb2(tmp_path / "g.fb2"), str(tmp_path / "g.epub"), "epub")
    assert r["parts"] == 2 and r["title"] == "Gitanjali Test"
    z, names = _xhtml_ok(r["out"])
    with zipfile.ZipFile(r["out"]) as z:
        opf = z.read("OEBPS/content.opf").decode()
        nav = z.read("OEBPS/nav.xhtml").decode()
    assert "<dc:creator>Rabindranath Tagore</dc:creator>" in opf and 'properties="cover-image"' in opf
    assert any("/images/" in n for n in names)
    assert "First Song" in nav and "Second Song" in nav                     # one chapter each, in the contents
    assert pymupdf.open(r["out"]).chapter_count == 2


def test_pdf_to_epub_and_a_scan_is_called_out(tmp_path):
    import pymupdf
    pdf = ec.convert(_epub(tmp_path / "b.epub"), str(tmp_path / "b.pdf"), "pdf")["out"]
    r = ec.convert(pdf, str(tmp_path / "back.epub"), "epub")
    _xhtml_ok(r["out"])
    assert not r["notes"] and pymupdf.open(r["out"]).chapter_count == 2     # split by the PDF's outline
    scan = pymupdf.open()                                                   # a "scanned" PDF: a picture, no text
    page = scan.new_page()
    page.insert_image(page.rect, stream=_png((240, 240, 240), (400, 560)))
    scan.save(str(tmp_path / "scan.pdf"))
    r = ec.convert(str(tmp_path / "scan.pdf"), str(tmp_path / "scan.epub"), "epub")
    assert r["notes"] and "OCR" in r["notes"][0]
    with pytest.raises(ec.EbookError, match="OCR"):
        ec.convert(str(tmp_path / "scan.pdf"), str(tmp_path / "scan.txt"), "txt")


def test_a_broken_book_fails_clearly_and_leaves_nothing(tmp_path):
    bad = tmp_path / "bad.mobi"
    bad.write_bytes(b"not a book " * 50)
    with pytest.raises(ec.EbookError, match="can't be read"):
        ec.convert(str(bad), str(tmp_path / "bad.epub"), "epub")
    assert not os.path.exists(tmp_path / "bad.epub") and not os.path.exists(tmp_path / "bad.epub.part")
    with pytest.raises(ec.EbookError):
        ec.convert(str(tmp_path / "x.docx"), str(tmp_path / "x.epub"), "epub")   # not a book format at all


def test_targets_output_names_and_own_format(tmp_path, monkeypatch):
    monkeypatch.setattr(ec, "calibre_exe", lambda: "")
    assert ec.targets_for("a.epub") == ["pdf", "txt"] and ec.targets_for("a.pdf") == ["epub", "txt"]
    assert ec.targets_for("a.mobi") == ["epub", "pdf", "txt"]                # no Kindle formats without Calibre
    monkeypatch.setattr(ec, "calibre_exe", lambda: "/x/ebook-convert")
    assert ec.targets_for("a.epub") == ["pdf", "txt", "azw3", "mobi"]
    assert ec.is_own_format("a.azw3", "azw3") and not ec.is_own_format("a.epub", "azw3")
    (tmp_path / "Book.epub").write_text("x")
    assert os.path.basename(ec.output_path(str(tmp_path / "Book.mobi"), "epub")) != "Book.epub"   # never overwrites


def test_kindle_formats_go_through_calibre(tmp_path, monkeypatch):
    src = _epub(tmp_path / "b.epub")
    monkeypatch.setattr(ec, "calibre_exe", lambda: "")
    with pytest.raises(ec.EbookError, match="Calibre"):
        ec.convert(src, str(tmp_path / "b.azw3"), "azw3")
    monkeypatch.setattr(ec, "calibre_exe", lambda: "/fake/ebook-convert")
    seen = []

    def fake_run(cmd, timeout):
        seen.append(cmd)
        open(cmd[2], "wb").write(b"AZW3 data")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(ec, "_run", fake_run)
    r = ec.convert(src, str(tmp_path / "b.azw3"), "azw3")
    assert open(r["out"], "rb").read() == b"AZW3 data" and seen[0][1] == os.path.abspath(src)
    monkeypatch.setattr(ec, "_run", lambda cmd, timeout: types.SimpleNamespace(returncode=1, stdout="",
                                                                                  stderr="Conversion error: bad"))
    with pytest.raises(ec.EbookError, match="Conversion error"):
        ec.convert(src, str(tmp_path / "c.azw3"), "azw3")


def test_conversion_runs_in_the_helper_process(tmp_path):
    from udp import pdf_jobs
    prog = []
    r = pdf_jobs.run("ebook_convert", progress=prog.append, memory_mb=2048, timeout=300,
                     src=_fb2(tmp_path / "g.fb2"), out=str(tmp_path / "g.epub"), fmt="epub")
    assert r["parts"] == 2 and os.path.getsize(r["out"]) > 0 and prog and prog[-1] == 1.0


# ================================================================== audio tags & cover
def _audio(tmp_path, ext):
    codec = {"mp3": "libmp3lame", "m4a": "aac", "flac": "flac", "opus": "libopus", "ogg": "libvorbis",
             "wma": "wmav2"}[ext]
    p = tmp_path / f"song.{ext}"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:a", codec, str(p)], check=True)
    return str(p)


@pytest.mark.parametrize("ext", ["mp3", "m4a", "flac", "opus", "ogg"])
def test_tags_and_cover_round_trip(tmp_path, ext):
    p = _audio(tmp_path, ext)
    cover = _png((10, 200, 10), (64, 64))
    os.utime(p, (1600000000, 1600000000))
    at.write(p, {"title": "Song A", "artist": "Tanmoy", "album": "Album X", "album_artist": "Various",
                 "date": "2024", "track": "3/12", "genre": "Folk"}, cover=cover)
    first = at.read(p)
    assert first["has_cover"] and first["tags"]["title"] == "Song A" and first["tags"]["album_artist"] == "Various"
    at.write(p, {"title": "Song B", "album": ""})                          # change one, clear one
    second = at.read(p)
    assert second["tags"]["title"] == "Song B" and "album" not in second["tags"]
    assert second["tags"]["artist"] == "Tanmoy" and second["tags"]["track"] == "3/12"   # the rest untouched
    assert at.read_cover(p) == cover                                      # the cover survived, byte for byte
    at.write(p, {}, remove_cover=True)
    assert not at.read(p)["has_cover"]
    assert int(os.stat(p).st_mtime) == 1600000000                         # "date modified" kept
    assert not [f for f in os.listdir(tmp_path) if "udp-tags-tmp" in f]   # no temporary files left


def test_wma_takes_tags_but_not_a_cover(tmp_path):
    p = _audio(tmp_path, "wma")
    at.write(p, {"title": "Old Format"})
    assert at.read(p)["tags"]["title"] == "Old Format"
    with pytest.raises(at.TagError, match="cover"):
        at.write(p, {}, cover=_png())


def test_a_failed_write_leaves_the_original_untouched(tmp_path, monkeypatch):
    p = _audio(tmp_path, "mp3")
    before = open(p, "rb").read()
    real = at._run

    def failing(cmd, timeout=180):
        if "udp-tags-tmp" in cmd[-1]:
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"Disk full")
        return real(cmd, timeout)
    monkeypatch.setattr(at, "_run", failing)
    with pytest.raises(at.TagError, match="Disk full"):
        at.write(p, {"title": "never saved"})
    assert open(p, "rb").read() == before


def test_many_files_one_bad_one_doesnt_stop_the_rest(tmp_path):
    good = _audio(tmp_path, "flac")
    bad = tmp_path / "fake.mp3"
    bad.write_bytes(b"this is text, not audio")
    res = dict(at.write_many([good, str(bad)], {"album": "Batch"}))
    assert res[good] == "" and res[str(bad)]
    assert at.read(good)["tags"]["album"] == "Batch"


def test_cover_pictures_are_normalised_and_checked():
    data, mime, w, h = at.prepare_cover(_png(size=(3000, 2000)))
    assert mime == "image/jpeg" and max(w, h) == at.MAX_COVER_SIDE       # scaled down
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (100, 100)).save(b, "BMP")
    assert at.prepare_cover(b.getvalue())[1] == "image/jpeg"             # any picture → JPEG
    with pytest.raises(at.TagError):
        at.prepare_cover(b"not a picture")


def test_guess_from_file_name():
    assert at.guess_from_name("01 - Arijit Singh - Tum Hi Ho (Official Video) [dQw4w9WgXcQ].mp3") == \
        {"track": "1", "artist": "Arijit Singh", "title": "Tum Hi Ho"}
    assert at.guess_from_name("Just A Title.flac") == {"title": "Just A Title"}


# ================================================================== the dialogs and the wiring
def _wait(cond, secs=15):
    from PySide6.QtWidgets import QApplication
    end = time.monotonic() + secs
    while time.monotonic() < end and not cond():
        QApplication.processEvents()
        time.sleep(0.02)
    return cond()


def test_tags_dialog_only_saves_what_changed(app, tmp_path):
    from PySide6.QtWidgets import QDialogButtonBox
    from udp.gui.format_tools import TagsDialog
    a, b = _audio(tmp_path, "mp3"), _audio(tmp_path, "flac")
    at.write(a, {"artist": "Same", "album": "One"})
    at.write(b, {"artist": "Same", "album": "Two"})
    one = TagsDialog(None, [a])
    assert _wait(lambda: one.bb.button(QDialogButtonBox.Save).isEnabled())
    assert one.fields["artist"].text() == "Same" and one.changes() == {}
    one.fields["genre"].setText("Folk")
    assert one.changes() == {"genre": "Folk"}
    many = TagsDialog(None, [a, b])
    assert _wait(lambda: many.bb.button(QDialogButtonBox.Save).isEnabled())
    assert many.fields["artist"].text() == "Same"                         # the same in both: shown
    assert many.fields["album"].text() == "" and "different" in many.fields["album"].placeholderText()
    assert not many.fields["title"].isEnabled()                           # per song, not for an album
    assert many.changes() == {}                                           # untouched "different" stays as it is
    many.fields["album"].setText("Whole Album")
    assert many.changes() == {"album": "Whole Album"}


def test_ebook_dialog_offers_the_right_targets(app, tmp_path, monkeypatch):
    monkeypatch.setattr(ec, "calibre_exe", lambda: "")
    from udp.gui.format_tools import EbookConvertDialog
    d = EbookConvertDialog(None, [_epub(tmp_path / "b.epub")], add_to_library=lambda outs: None)
    keys = [d.target.itemData(i) for i in range(d.target.count())]
    assert keys == ["pdf", "txt"] and d.kindle.isVisibleTo(d)             # Calibre hint shown
    d.target.setCurrentIndex(0)
    assert d.pdf_opts.isVisibleTo(d)                                      # page size / text size for a re-flow book


def test_routing_and_batch_actions(tmp_path):
    from udp.gui.file_actions import batch_actions
    from udp.gui.main_window import MainWindow
    calls = []
    fake = types.SimpleNamespace(open_files_batch=lambda paths, where: calls.append((paths, where)),
                                 need_pack=lambda pack: True)        # (Phase 74: the needed pack is chosen)
    song = tmp_path / "s.mp3"
    song.write_bytes(b"x")
    MainWindow.open_file_in_app(fake, str(song), "tags")
    MainWindow.open_file_in_app(fake, str(song), "ebook")
    assert calls == [([str(song)], "tags"), ([str(song)], "ebook")]
    assert [w for _l, _i, w in batch_actions(["a.mp3", "b.flac"])] == ["tags"]
    assert [w for _l, _i, w in batch_actions(["a.epub", "b.pdf", "c.mobi"])] == ["ebook"]
    assert batch_actions(["a.mp3", "b.pdf"]) == [] and batch_actions(["a.mp3"]) == []   # mixed / single: none
