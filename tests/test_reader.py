"""Phase 14: reader engine and library."""
import io
import json
import os
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pymupdf
import pytest
from PIL import Image

from udp import reader_core as rc
from udp.library import Library


def make_pdf(path, pages=3, form=False):
    d = pymupdf.open()
    for i in range(pages):
        p = d.new_page(width=400, height=500)
        p.insert_text((50, 80), f"Chapter {i + 1}: The quick brown fox jumps over the lazy dog.", fontsize=12)
        p.insert_text((50, 110), "Photosynthesis converts light energy into chemical energy.", fontsize=12)
    d.set_toc([[1, "Chapter 1", 1], [1, "Chapter 2", 2], [2, "Section 2.1", 2]])
    d.set_metadata({"title": "Test Book", "author": "Tanmoy Khatua"})
    if form:
        w = pymupdf.Widget()
        w.field_name, w.field_type = "full_name", pymupdf.PDF_WIDGET_TYPE_TEXT
        w.rect = pymupdf.Rect(50, 200, 300, 225)
        d[0].add_widget(w)
        c = pymupdf.Widget()
        c.field_name, c.field_type = "agree", pymupdf.PDF_WIDGET_TYPE_CHECKBOX
        c.rect = pymupdf.Rect(50, 240, 70, 260)
        d[0].add_widget(c)
    d.save(path)
    return path


def make_epub(path, chapters=6):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                   'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                   'full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(chapters))
        spine = "".join(f'<itemref idref="c{i}"/>' for i in range(chapters))
        z.writestr("OEBPS/content.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" '
                   'version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   '<dc:title>My Epub Novel</dc:title><dc:creator>Jane Writer</dc:creator><dc:identifier id="id">x'
                   f'</dc:identifier></metadata><manifest>{items}</manifest><spine>{spine}</spine></package>')
        para = "<p>" + "Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 12 + "</p>"
        for i in range(chapters):
            z.writestr(f"OEBPS/c{i}.xhtml", f'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml">'
                       f'<body><h1>Chapter {i + 1}</h1>{para * 4}</body></html>')
    return path


def test_formats_open_and_reflow(tmp_path):
    ep = rc.open_document(make_epub(tmp_path / "novel.epub"), font_size=9)
    small = ep.page_count
    rc.relayout(ep, 18)
    assert ep.reflowable and ep.page_count > small             # bigger font -> more pages
    ep.close()
    txt = tmp_path / "notes.txt"
    txt.write_text("line one\n\n\n\n\nline two\n")
    t = rc.open_document(str(txt))
    text = rc.page_text(t, 0)
    assert "line one" in text and "line two" in text and "\n\n\n" not in text   # blank lines trimmed
    t.close()
    cbz = tmp_path / "comic.cbz"
    with zipfile.ZipFile(cbz, "w") as z:
        for i in range(3):
            b = io.BytesIO()
            Image.new("RGB", (300, 400), (i * 80, 20, 20)).save(b, "PNG")
            z.writestr(f"{i:02d}.png", b.getvalue())
    c = rc.open_document(str(cbz))
    assert c.page_count == 3
    c.close()
    fb2 = tmp_path / "book.fb2"
    fb2.write_text('<?xml version="1.0" encoding="utf-8"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                   '<body><section><p>Hello FB2 world</p></section></body></FictionBook>', encoding="utf-8")
    f = rc.open_document(str(fb2))
    assert "Hello FB2 world" in rc.page_text(f, 0)
    f.close()
    with pytest.raises(rc.UnsupportedFormat, match="CHM"):
        rc.open_document(str(tmp_path / "old.chm"))


def test_themes_render(tmp_path):
    d = rc.open_document(make_pdf(tmp_path / "a.pdf"))
    normal = d_pix = rc.render_page(d, 0, zoom=1.0)
    assert normal.pixel(5, 5) == (255, 255, 255)
    night = rc.render_page(d, 0, zoom=1.0, theme="Night")
    assert night.pixel(5, 5) == (0x12, 0x12, 0x12)             # paper colour
    sepia = rc.render_page(d, 0, zoom=1.0, theme="Sepia")
    assert sepia.pixel(5, 5) == (0xf4, 0xec, 0xd8)
    assert len(rc.THEMES) >= 12
    d.close()


def test_text_search_toc_dictionary_word(tmp_path):
    d = rc.open_document(make_pdf(tmp_path / "a.pdf"))
    assert rc.toc(d) == [(1, "Chapter 1", 0), (1, "Chapter 2", 1), (2, "Section 2.1", 1)]
    hits = rc.search(d, "Photosynthesis")
    assert len(hits) == 3 and hits[1][0] == 1
    page, r = hits[0]
    assert rc.word_at(d, page, (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2) == "Photosynthesis"
    paras = rc.reflow_text(d, 0)
    assert any("quick brown fox" in p for p in paras)
    assert "translate.google.com" in rc.translate_url("hello", "bn")
    d.close()


def test_annotations_ink_notes_saved_into_pdf(tmp_path):
    path = make_pdf(tmp_path / "a.pdf")
    d = rc.open_document(path)
    r = rc.search(d, "quick brown fox")[0][1]
    for kind in rc.ANNOT_KINDS:
        assert rc.add_text_markup(d, 0, r, kind) >= 3
    rc.add_note(d, 0, 300, 50, "Remember this")
    rc.add_ink(d, 0, [[(60, 300), (120, 330), (180, 300)]])
    rc.save(d)
    d.close()
    d2 = rc.open_document(path)
    types = sorted(t for _x, t, _c in rc.list_annotations(d2, 0))
    assert types == ["Highlight", "Ink", "Squiggly", "StrikeOut", "Text", "Underline"]
    x = rc.list_annotations(d2, 0)[0][0]
    rc.delete_annotation(d2, 0, x)
    assert len(rc.list_annotations(d2, 0)) == 5
    d2.close()
    ep = rc.open_document(make_epub(tmp_path / "n.epub"))
    with pytest.raises(rc.UnsupportedFormat):
        rc.add_note(ep, 0, 10, 10, "x")
    ep.close()


def test_pdf_form_filling(tmp_path):
    path = make_pdf(tmp_path / "form.pdf", form=True)
    d = rc.open_document(path)
    fields = {f["name"]: f for f in rc.form_fields(d)}
    assert fields["full_name"]["type"] == "Text" and fields["agree"]["type"] == "CheckBox"
    assert rc.set_field(d, 0, "full_name", "Tanmoy Khatua") and rc.set_field(d, 0, "agree", True)
    out = rc.save(d, str(tmp_path / "filled.pdf"))
    d.close()
    d2 = rc.open_document(out)
    got = {f["name"]: f["value"] for f in rc.form_fields(d2)}
    assert got["full_name"] == "Tanmoy Khatua" and got["agree"] not in ("Off", "", None, False)
    d2.close()


def test_library_shelves_and_sync(tmp_path):
    books = tmp_path / "books"
    books.mkdir()
    make_pdf(books / "a.pdf")
    make_epub(books / "novel.epub")
    (books / "readme.docx").write_text("not a book")
    lib = Library(tmp_path / "lib1.db")
    added = lib.add_folder(str(books))
    assert len(added) == 2
    pdf = lib.by_path(str(books / "a.pdf"))
    assert pdf.title == "Test Book" and pdf.author == "Tanmoy Khatua" and pdf.pages == 3
    epub = lib.by_path(str(books / "novel.epub"))
    assert epub.title == "My Epub Novel" and epub.author == "Jane Writer"
    pdf.favorite, pdf.tags, pdf.page, pdf.last_opened = True, ["study"], 2, time.time()
    pdf.bookmarks = [{"page": 1, "label": "Important"}]
    lib.update(pdf)
    assert [b.title for b in lib.query("favorites")] == ["Test Book"]
    assert [b.title for b in lib.query("tag:study")] == ["Test Book"]
    assert [b.title for b in lib.query("author:Jane Writer")] == ["My Epub Novel"]
    assert [b.title for b in lib.query("all", "novel")] == ["My Epub Novel"]
    # second PC: same files, separate database, shared cloud folder
    cloud = tmp_path / "OneDrive"
    assert lib.sync_folder(str(cloud)) == 0
    lib2 = Library(tmp_path / "lib2.db")
    lib2.add_folder(str(books))
    assert lib2.sync_folder(str(cloud)) >= 1
    b2 = lib2.by_path(str(books / "a.pdf"))
    assert b2.page == 2 and b2.favorite and b2.bookmarks[0]["label"] == "Important"
    # newer change on PC 2 flows back to PC 1
    time.sleep(0.01)
    b2.page = 0
    lib2.update(b2)
    lib2.sync_folder(str(cloud))
    lib.sync_folder(str(cloud))
    assert lib.by_path(str(books / "a.pdf")).page == 0


def test_webdav_sync(tmp_path):
    store = {}

    class DAV(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.headers.get("Authorization") is None:
                self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers(); return
            data = store.get(self.path)
            self.send_response(200 if data else 404)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            self.wfile.write(data or b"")

        def do_PUT(self):
            store[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(201); self.send_header("Content-Length", "0"); self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), DAV)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/dav"
    make_pdf(tmp_path / "a.pdf")
    lib = Library(tmp_path / "l.db")
    b = lib.add(str(tmp_path / "a.pdf"))
    b.page = 1
    lib.update(b)
    lib.sync_webdav(url, "me", "secret")
    assert json.loads(store["/dav/UniversalDownloaderPro-library.json"])["books"]
    srv.shutdown()
