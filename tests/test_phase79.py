"""Phase 79: page tools and standards – crop (margins as seen, the white border found by itself), resize to
another paper (text stays text, links and comments follow), page labels, headers / footers, Bates numbers across
files, text and picture watermarks, a background, where the space goes, PDF → HTML / RTF, PDF/A, the accessibility
check and fixes, web capture with depth – and the three new tools in PDF Tools."""
import http.server
import os
import threading
import time

import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image

from udp import pdf_pages as pp
from udp.pdf_tools import PdfError

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


def _doc(path, pages=3, rotate_second=True, link=True):
    d = fitz.open()
    for i in range(pages):
        p = d.new_page(width=612, height=792)
        p.insert_text((72, 100), f"Chapter {i + 1} Hello", fontsize=14)
        p.draw_rect(fitz.Rect(72, 300, 300, 400), fill=(1, 0, 0))
    if rotate_second and pages > 1:
        d[1].set_rotation(90)
    if link:
        d[0].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(72, 85, 200, 105), "uri": "https://example.com"})
        d[0].add_highlight_annot(fitz.Rect(72, 85, 200, 105))
    d.save(str(path))
    return str(path)


def _pix(page, dpi=36):
    pix = page.get_pixmap(dpi=dpi)
    return np.array(Image.frombytes("RGB", (pix.width, pix.height), pix.samples)).astype(int)


# ------------------------------------------------------------------ crop
def test_crop_by_margins_as_seen_also_on_turned_pages(tmp_path):
    src = _doc(tmp_path / "a.pdf")
    out, n = pp.crop_pages(src, str(tmp_path / "c.pdf"), (10, 20, 0, 0))
    d = fitz.open(out)
    assert n == 3
    mm = pp.MM
    assert d[0].rect.width == pytest.approx(612 - 10 * mm, abs=0.5) and d[0].rect.height == pytest.approx(792 - 20 * mm, abs=0.5)
    # the turned page: 10 mm off its left and 20 mm off its top *as seen*
    assert d[1].rect.width == pytest.approx(792 - 10 * mm, abs=0.5) and d[1].rect.height == pytest.approx(612 - 20 * mm, abs=0.5)
    assert "Chapter 1" in d[0].get_text()
    with pytest.raises(PdfError):
        pp.crop_pages(src, str(tmp_path / "x.pdf"), (200, 0, 200, 0))           # (bigger than the page)
    back, _n = pp.uncrop_pages(out, str(tmp_path / "u.pdf"))
    assert fitz.open(back)[0].rect == fitz.Rect(0, 0, 612, 792)


def test_auto_crop_takes_off_the_white_border(tmp_path):
    src = _doc(tmp_path / "a.pdf", link=False)
    out, n = pp.crop_pages(src, str(tmp_path / "c.pdf"), auto=True, pad_mm=0)
    d = fitz.open(out)
    r = d[0].rect
    assert r.width == pytest.approx(228, abs=3) and r.height == pytest.approx(315, abs=6)   # (text + the box)
    assert d[2].rect == r and d[1].rect.width == pytest.approx(r.height, abs=0.5)            # (same box, turned)
    assert "Chapter 3" in d[2].get_text()
    # a full-page white background doesn't stop it; a page with an offset media box works
    e = fitz.open()
    p = e.new_page(width=600, height=800)
    p.draw_rect(p.rect, color=None, fill=(1, 1, 1))
    p.insert_text((300, 400), "Middle", fontsize=20)
    e.xref_set_key(p.xref, "MediaBox", "[100 100 700 900]")
    e.save(str(tmp_path / "o.pdf"))
    out2, _n = pp.crop_pages(str(tmp_path / "o.pdf"), str(tmp_path / "o2.pdf"), auto=True, pad_mm=2)
    q = fitz.open(out2)[0]
    assert q.rect.width < 120 and "Middle" in q.get_text()
    blank = fitz.open()
    blank.new_page()
    blank.save(str(tmp_path / "b.pdf"))
    with pytest.raises(PdfError):
        pp.crop_pages(str(tmp_path / "b.pdf"), str(tmp_path / "b2.pdf"), auto=True)


# ------------------------------------------------------------------ resize
def test_resize_to_a4_keeps_text_links_and_comments(tmp_path):
    src = _doc(tmp_path / "a.pdf")
    out, n = pp.resize_pages(src, str(tmp_path / "r.pdf"), "a4")
    d = fitz.open(out)
    assert n == 3
    for p in d:
        assert p.mediabox.width == pytest.approx(595.28, abs=0.1) and p.mediabox.height == pytest.approx(841.89, abs=0.1)
    s = min(595.276 / 612, 841.89 / 792)
    blk = d[0].get_text("blocks")[0]
    assert blk[4].startswith("Chapter 1") and blk[0] == pytest.approx(72 * s, abs=1.5)
    page0 = d[0]                                                      # (an annotation lives as long as its page)
    link = page0.get_links()[0]
    assert link["uri"] == "https://example.com" and link["from"].x0 == pytest.approx(72 * s, abs=1.5)
    hl = next(iter(page0.annots()))
    assert abs(hl.rect.x0 - link["from"].x0) < 8                       # (the highlight moved with the words)
    a = _pix(d[0])
    red = np.argwhere((a[..., 0] > 200) & (a[..., 1] < 60))
    assert len(red) and red[:, 1].min() >= 0                          # (the drawing is there, inside the page)
    assert d[1].rect.width > d[1].rect.height                          # (the turned page stays landscape as seen)
    # keep the size, landscape paper, my own size
    out2, _n = pp.resize_pages(src, str(tmp_path / "k.pdf"), "a3", mode="keep", orient="landscape")
    k = fitz.open(out2)
    assert k[0].rect.width > k[0].rect.height
    assert k[0].get_text("blocks")[0][2] - k[0].get_text("blocks")[0][0] == pytest.approx(
        fitz.open(src)[0].get_text("blocks")[0][2] - fitz.open(src)[0].get_text("blocks")[0][0], abs=0.5)
    out3, _n = pp.resize_pages(src, str(tmp_path / "m.pdf"), "custom", 100, 100, pages="1")
    assert fitz.open(out3)[0].rect.width == pytest.approx(100 * pp.MM, abs=0.2)
    assert fitz.open(out3)[2].rect.width == 612


# ------------------------------------------------------------------ labels
def test_page_labels(tmp_path):
    src = _doc(tmp_path / "a.pdf", pages=6, rotate_second=False, link=False)
    rules = [{"startpage": 0, "style": "r"}, {"startpage": 2, "style": "D"},
             {"startpage": 5, "style": "D", "prefix": "A-", "firstpagenum": 1}]
    assert pp.label_preview(rules, 6) == ["i", "ii", "1", "2", "3", "A-1"]
    assert pp.label_preview([{"startpage": 3, "style": "R"}], 5) == ["1", "2", "3", "I", "II"]   # (a 1, 2 … start)
    out, n = pp.set_page_labels(src, str(tmp_path / "l.pdf"), rules)
    assert n == 3 and [p.get_label() for p in fitz.open(out)] == ["i", "ii", "1", "2", "3", "A-1"]
    assert pp.page_labels(out)[2]["startpage"] == 5
    out2, n2 = pp.set_page_labels(out, str(tmp_path / "l2.pdf"), [])
    assert n2 == 0 and not fitz.open(out2).get_page_labels()


# ------------------------------------------------------------------ headers, Bates, watermarks, background
def test_headers_and_footers(tmp_path):
    src = _doc(tmp_path / "report.pdf")
    out, n = pp.headers_footers(src, str(tmp_path / "h.pdf"), {"top-left": "{file}", "bottom-center":
                                                                 "Page {n} of {total}", "top-right": "{date}"},
                                skip_first=True)
    d = fitz.open(out)
    assert n == 2 and "Page" not in d[0].get_text()
    t = d[2].get_text()
    assert "report" in t and "Page 2 of 2" in t and time.strftime("%Y") in t
    blk = [b for b in d[2].get_text("blocks") if "Page 2 of 2" in b[4]][0]
    assert blk[1] > 700 and abs((blk[0] + blk[2]) / 2 - 306) < 15             # (bottom, centred)
    turned = [b for b in d[1].get_text("blocks") if "Page 1 of 2" in b[4]]
    assert turned
    with pytest.raises(PdfError):
        pp.headers_footers(src, str(tmp_path / "x.pdf"), {"top-left": "  "})


def test_bates_numbers_go_on_across_files(tmp_path):
    a = _doc(tmp_path / "a.pdf", pages=3, link=False)
    b = _doc(tmp_path / "b.pdf", pages=2, link=False)
    res = pp.bates_files([a, b], "", "ABC", 7, 6, "-X")
    assert [(r[1], r[2]) for r in res] == [(7, 9), (10, 11)]
    assert "ABC000009-X" in fitz.open(res[0][0])[2].get_text()
    assert "ABC000010-X" in fitz.open(res[1][0])[0].get_text()
    assert res[0][0].endswith("a_Bates.pdf")
    assert pp.bates_text("", 5, 3, "") == "005"


def _logo(path):
    im = Image.new("RGB", (200, 100), (255, 0, 0))
    im.paste((0, 0, 255), (100, 0, 200, 100))
    im.save(path)
    return str(path)


def test_picture_watermark_is_upright_on_every_turn(tmp_path):
    logo = _logo(tmp_path / "logo.png")
    for rot in (0, 90, 180, 270):
        d = fitz.open()
        p = d.new_page(width=600, height=800)
        p.set_rotation(rot)
        d.save(str(tmp_path / "r.pdf"))
        out, _n = pp.image_watermark(str(tmp_path / "r.pdf"), str(tmp_path / "w.pdf"), logo, opacity=1.0,
                                     width_pct=50)
        a = _pix(fitz.open(out)[0])
        red = np.argwhere((a[..., 0] > 200) & (a[..., 2] < 60)).mean(0)
        blue = np.argwhere((a[..., 2] > 200) & (a[..., 0] < 60)).mean(0)
        assert red[1] < blue[1] and abs(red[0] - blue[0]) < 3, rot                    # (red left of blue)
    # see-through, tiled
    out, _n = pp.image_watermark(str(tmp_path / "r.pdf"), str(tmp_path / "t.pdf"), logo, opacity=0.3,
                                 width_pct=20, layout="tile")
    a = _pix(fitz.open(out)[0])
    pinkish = (a[..., 0] > 240) & (a[..., 1] > 150) & (a[..., 1] < 210)
    assert pinkish.sum() > 50 and not ((a[..., 0] > 200) & (a[..., 1] < 60)).any()      # (light, not solid red)
    assert len(fitz.open(out)[0].get_images()) >= 1


def test_text_watermark_and_background(tmp_path):
    src = _doc(tmp_path / "a.pdf", link=False)
    from udp import pdf_tools as pt
    out, _n = pt.add_watermark(src, str(tmp_path / "w.pdf"), "DRAFT")
    assert "DRAFT" in fitz.open(out)[0].get_text()
    out, n = pp.background(src, str(tmp_path / "bg.pdf"), color="#eaf2fb")
    a = _pix(fitz.open(out)[0])
    assert tuple(a[5, 5]) == pytest.approx((234, 242, 251), abs=3)                 # (the empty corner)
    assert (a[..., 0] > 200).any() and ((a[..., 0] > 200) & (a[..., 1] < 60)).any()   # (the red box still on top)
    out, _n = pp.background(src, str(tmp_path / "bgi.pdf"), image=_logo(tmp_path / "l.png"))
    a = _pix(fitz.open(out)[0])
    assert ((a[..., 2] > 200) & (a[..., 0] < 60)).any()
    with pytest.raises(PdfError):
        pp.background(src, str(tmp_path / "x.pdf"))


# ------------------------------------------------------------------ space, HTML, RTF
def test_where_the_space_goes(tmp_path):
    d = fitz.open()
    p = d.new_page()
    rng = np.random.default_rng(0)
    noise = Image.fromarray(rng.integers(0, 255, (400, 400, 3), dtype=np.uint8))
    buf = tmp_path / "n.png"
    noise.save(buf)
    p.insert_image(fitz.Rect(50, 50, 300, 300), filename=str(buf))
    p.insert_font(fontname="F0", fontfile=str(__import__("udp.tools", fromlist=["x"]).resource_path(
        "assets/fonts/Inter-Regular.ttf")))
    p.insert_text((50, 400), "Hello there", fontname="F0", fontsize=12)
    d.embfile_add("notes.txt", b"x" * 20000)
    d.save(str(tmp_path / "s.pdf"))
    rep = pp.space_report(str(tmp_path / "s.pdf"))
    kinds = {r[0]: r[2] for r in rep["rows"]}
    assert rep["rows"][0][0] == "images" and kinds["images"] > 300_000
    assert "fonts" in kinds and "files" in kinds and "content" in kinds
    assert sum(kinds.values()) == rep["total"]


def test_pdf_to_html_and_rtf(tmp_path):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 80), "Heading here", fontsize=20, fontname="hebo")
    p.insert_text((72, 120), "Plain text and Café ✓", fontsize=11, fontname="helv", color=(0.8, 0, 0))
    _logo(tmp_path / "l.png")
    p.insert_image(fitz.Rect(72, 150, 272, 250), filename=str(tmp_path / "l.png"))
    d.new_page().insert_text((72, 80), "Second page", fontsize=11)
    d.set_metadata({"title": "My <Doc>"})
    d.save(str(tmp_path / "s.pdf"))
    ex = open(pp.pdf_to_html(str(tmp_path / "s.pdf"), str(tmp_path / "e.html")), encoding="utf-8").read()
    assert "<title>My &lt;Doc&gt;</title>" in ex and "Heading here" in ex and "data:image" in ex
    assert ex.count("class='page'") == 2
    fl = open(pp.pdf_to_html(str(tmp_path / "s.pdf"), str(tmp_path / "f.html"), "flow"), encoding="utf-8").read()
    assert "Second page" in fl and "class='flow'" in fl and "position:absolute" not in fl
    rtf = open(pp.pdf_to_rtf(str(tmp_path / "s.pdf"), str(tmp_path / "r.rtf")), encoding="ascii").read()
    assert rtf.startswith("{\\rtf1") and rtf.rstrip().endswith("}")
    assert "\\b " in rtf and "Heading here" in rtf and "\\page" in rtf and "\\pngblip" in rtf
    assert "Caf\\u233?" in rtf and "\\red204\\green0\\blue0" in rtf
    assert pp._rtf_text("✓ {x}") == "\\u10003? \\{x\\}" and pp._rtf_text("😀") == "\\u-10179?\\u-8704?"
    assert rtf.count("{") == rtf.count("}")


# ------------------------------------------------------------------ PDF/A, accessibility
def test_make_pdfa_fixes_what_stands_in_the_way(tmp_path):
    src = _doc(tmp_path / "a.pdf")
    d = fitz.open(src)
    d.embfile_add("x.txt", b"hello")
    js = d.get_new_xref()
    d.update_object(js, "<< /S /JavaScript /JS (app.alert(1)) >>")
    d.xref_set_key(d.pdf_catalog(), "OpenAction", f"{js} 0 R")
    d.saveIncr() if False else d.save(str(tmp_path / "b.pdf"))
    before = dict((t, s) for s, t in pp.pdfa_check(str(tmp_path / "b.pdf")))
    fails = [t for t, s in before.items() if s == "fail"]
    assert any("PDF/A" in t for t in fails) and any("JavaScript" in t for t in fails)
    assert any("Fonts not in the file: Helvetica" in t for t in fails) and any("output intent" in t for t in fails)
    out, notes = pp.make_pdfa(str(tmp_path / "b.pdf"), str(tmp_path / "pdfa.pdf"))
    assert any("JavaScript removed" in n for n in notes) and any("rebuilt" in n for n in notes)
    assert any("Attached files removed" in n for n in notes)
    after = pp.pdfa_check(out)
    assert not [t for s, t in after if s == "fail"], after
    a = fitz.open(out)
    assert "Chapter 1 Hello" in a[0].get_text()                         # (still searchable)
    assert a[1].rotation == 90 and a.page_count == 3
    xmp = a.get_xml_metadata()
    assert "<pdfaid:part>2</pdfaid:part>" in xmp and "<pdfaid:conformance>B</pdfaid:conformance>" in xmp
    assert a.metadata["title"] == "b" and ">b</rdf:li>" in xmp
    assert not a.metadata.get("encryption") and "/ID" in a.pdf_trailer()
    # 3b keeps the attachment
    out3, notes3 = pp.make_pdfa(str(tmp_path / "b.pdf"), str(tmp_path / "pdfa3.pdf"), part="3b")
    assert fitz.open(out3).embfile_count() == 1 and "<pdfaid:part>3</pdfaid:part>" in fitz.open(out3).get_xml_metadata()
    with pytest.raises(PdfError):
        pp.make_pdfa(src, str(tmp_path / "no.pdf"), rebuild=False)


def test_a_file_with_embedded_fonts_isnt_rebuilt(tmp_path):
    from udp.tools import resource_path
    d = fitz.open()
    p = d.new_page()
    p.insert_font(fontname="F0", fontfile=str(resource_path("assets/fonts/Inter-Regular.ttf")))
    p.insert_text((72, 80), "Vector text", fontname="F0", fontsize=12)
    d.save(str(tmp_path / "e.pdf"))
    out, notes = pp.make_pdfa(str(tmp_path / "e.pdf"), str(tmp_path / "ea.pdf"))
    assert not any("rebuilt" in n for n in notes)
    assert not fitz.open(out)[0].get_images()                         # (still vector text)


def test_accessibility_check_and_fix(tmp_path):
    src = _doc(tmp_path / "a.pdf")
    d = fitz.open(src)
    w = fitz.Widget()
    w.field_name, w.field_type, w.rect = "first_name", fitz.PDF_WIDGET_TYPE_TEXT, fitz.Rect(72, 500, 250, 520)
    d[2].add_widget(w)
    d.save(str(tmp_path / "f.pdf"))
    rows = {r["key"]: r for r in pp.a11y_check(str(tmp_path / "f.pdf"))}
    assert rows["tagged"]["status"] == "fail" and not rows["tagged"]["fix"]
    assert rows["title"]["status"] == "fail" and rows["title"]["fix"]
    assert rows["lang"]["status"] == "fail" and rows["fields"]["status"] == "fail"
    assert rows["text"]["status"] == "ok" and rows["links"]["status"] == "manual"
    out, done = pp.a11y_fix(str(tmp_path / "f.pdf"), str(tmp_path / "x.pdf"), title="Annual report", lang="bn-IN")
    assert "Language: Bengali" in done and any("form field" in x for x in done)
    after = {r["key"]: r["status"] for r in pp.a11y_check(out)}
    assert after["title"] == after["lang"] == after["fields"] == after["tabs"] == "ok"
    x = fitz.open(out)
    assert x.metadata["title"] == "Annual report"
    p2 = x[2]
    assert x.xref_get_key(next(iter(p2.widgets())).xref, "TU")[1] == "First name"
    # a scanned page is found
    s = fitz.open()
    s.new_page().insert_image(fitz.Rect(0, 0, 200, 100), filename=_logo(tmp_path / "l.png"))
    s.save(str(tmp_path / "scan.pdf"))
    assert {r["key"]: r for r in pp.a11y_check(str(tmp_path / "scan.pdf"))}["text"]["status"] == "fail"


# ------------------------------------------------------------------ web capture
class _Site(http.server.BaseHTTPRequestHandler):
    PAGES = {"/": ("Home", ["/a.html", "/b.html", "https://other.example/x.html"]),
             "/a.html": ("Page A", ["/c.html"]), "/b.html": ("Page B", []), "/c.html": ("Page C", [])}

    def do_GET(self):
        if self.path == "/robots.txt":
            body, ctype = b"User-agent: *\nDisallow: /b.html\n", "text/plain"
        elif self.path in self.PAGES:
            t, links = self.PAGES[self.path]
            body = (f"<html><head><title>{t}</title></head><body><h1>{t}</h1>" +
                    "".join(f"<a href='{u}'>{u}</a>" for u in links) + "</body></html>").encode()
            ctype = "text/html"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_web_capture_follows_links_on_the_site(tmp_path, monkeypatch):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    from udp import pdf_convert
    printed = []

    def fake_print(url, out, timeout=90):                       # (no browser in the test workspace)
        printed.append(url)
        d = fitz.open()
        d.new_page().insert_text((72, 72), url)
        d.set_metadata({"title": "Title of " + url.rsplit("/", 1)[-1]})
        d.save(out)
        return out
    monkeypatch.setattr(pdf_convert, "web_to_pdf", fake_print)
    monkeypatch.setattr(pdf_convert, "browser_exe", lambda: "/usr/bin/true")
    try:
        out, n, failed = pp.web_capture(base + "/", str(tmp_path / "site.pdf"), depth=1, max_pages=10)
        assert failed == 0 and n == 2                              # (home and a – b is barred by robots.txt)
        assert printed == [base + "/", base + "/a.html"]
        toc = fitz.open(out).get_toc()
        assert [t[2] for t in toc] == [1, 2] and toc[1][1] == "Title of a.html"
        printed.clear()
        out2, n2, _f = pp.web_capture(base + "/", str(tmp_path / "site2.pdf"), depth=2, max_pages=10)
        assert n2 == 3 and printed[-1] == base + "/c.html"
        printed.clear()
        _o, n3, _f = pp.web_capture(base + "/", str(tmp_path / "site3.pdf"), depth=2, max_pages=2)
        assert n3 == 2
    finally:
        srv.shutdown()
    monkeypatch.setattr(pdf_convert, "browser_exe", lambda: None)
    with pytest.raises(PdfError):
        pp.web_capture(base + "/", str(tmp_path / "x.pdf"))


# ------------------------------------------------------------------ the tools
def _page(app):  # noqa: F811
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    pg = PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    pump(app, 0.2)
    return pg


def test_the_three_new_tools(app, tmp_path):  # noqa: F811
    from udp.gui import pdf_page as gp
    src = _doc(tmp_path / "doc.pdf", pages=4)
    pg = _page(app)
    names = [t[1] for t in gp.TOOLS]
    assert {"Crop & resize pages", "Headers, footers & Bates", "PDF/A & accessibility"} <= set(names)
    assert "pagesetup" in dict(gp.CATEGORIES)["Edit"] and "standards" in dict(gp.CATEGORIES)["Convert"]
    # crop & resize, page labels
    pg.show_tool("pagesetup")
    t = pg.tool("pagesetup")
    assert [t.tabs.tabText(i) for i in range(t.tabs.count())] == ["Crop", "Resize", "Page labels"]
    t.open_path(src)
    pump(app, 0.2)
    assert t.info.text() == "4 page(s)" and t.l_table.rowCount() == 1
    t.c_go.click()
    assert wait(app, lambda: t.result.paths, 60), t.result.msg.text()
    assert "Cropped 4 page(s)" in t.result.msg.text() and fitz.open(t.result.paths[0])[0].rect.width < 300
    t._label_row(3, "D")
    t.l_table.cellWidget(0, 1).setCurrentIndex(t.l_table.cellWidget(0, 1).findData("r"))
    assert "i, ii, 1, 2" in t.l_preview.text()
    t.l_go.click()
    assert wait(app, lambda: t.result.paths and "label" in t.result.msg.text(), 60), t.result.msg.text()
    assert [p.get_label() for p in fitz.open(t.result.paths[0])] == ["i", "ii", "1", "2"]
    # headers & Bates
    pg.show_tool("stamps")
    s = pg.tool("stamps")
    assert s.tabs.count() == 5
    s.open_path(src)
    s.hf["top-right"].setText("{file}")
    s.h_go.click()
    assert wait(app, lambda: s.result.paths, 60), s.result.msg.text()
    assert "Page 4 of 4" in fitz.open(s.result.paths[0])[3].get_text()
    s.b_prefix.setText("ZX")
    assert s.b_example.text() == "ZX000001"
    s.b_go.click()
    assert wait(app, lambda: s.result.paths and "numbered" in s.result.msg.text(), 60), s.result.msg.text()
    assert "ZX000001 – ZX000004" in s.result.msg.text()
    # PDF/A & accessibility
    pg.show_tool("standards")
    a = pg.tool("standards")
    a.open_path(src)
    a.a_check.click()
    assert wait(app, lambda: a.a_list.topLevelItemCount() > 3, 60), a.result.msg.text()
    a.a_go.click()
    assert wait(app, lambda: a.result.paths, 120), a.result.msg.text()
    assert "_PDFA" in a.result.paths[0]
    a.x_check.click()
    assert wait(app, lambda: a.x_list.topLevelItemCount() > 3 and a.x_check.isEnabled(), 60)
    assert "can be fixed here" in a.result.msg.text()
    # PDF → HTML in Convert from PDF, the space report in Compress
    pg.show_tool("from")
    f = pg.tool("from")
    f.open_path(src)
    f.fmt.setCurrentIndex(f.fmt.findData("rtf"))
    f.go.click()
    assert wait(app, lambda: f.result.paths, 60) and f.result.paths[0].endswith(".rtf")
    pg.show_tool("compress")
    c = pg.tool("compress")
    c.open_path(src)
    c.space_b.click()
    assert wait(app, lambda: c.space_t.topLevelItemCount() > 0, 60) and "in all" in c.result.msg.text()
    pg.show_tool("to")
    to = pg.tool("to")
    to.add_paths([src, "https://example.com"])
    to.out.set(str(tmp_path / "x.pdf"))
    to.depth.setCurrentIndex(1)
    to.go.click()
    assert "just one web page" in to.result.msg.text()
    pg.close()
