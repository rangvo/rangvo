"""Phase 133 – PDF → Word: "Exact layout", "Editable text (flowing)" and "Automatic". Pages with a background picture and a
table or columns came out overlapped, a decorated scan as pages of junk. Every test makes the page, converts it with the real
function and reads the .docx; the last ones open it with LibreOffice, where that is installed."""
import os
import re
import shutil
import subprocess
import zipfile

import cv2
import numpy as np
import pymupdf as fitz
import pytest

from udp import docx_layout as dl
from udp import pdf_convert as pcv

from .test_phase85 import qapp_85  # noqa: F401
from .test_phase101 import page  # noqa: F401
from .test_phase129 import needs_ben, needs_eng  # noqa: F401

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WPS = "{http://schemas.microsoft.com/office/word/2010/wordprocessingShape}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
TABLE = [["Site", "Machine", "Visits", "Status"], ["Howrah", "Autorefractor", "4", "Done"],
         ["Salt Lake", "Slit lamp", "2", "Waiting"], ["Garia", "Lensmeter", "3", "Done"], ["Dum Dum", "Tonometer", "1", "Later"]]
LEFT = ("The visits in the first half of the month went to plan. Every machine was cleaned, checked and set again, and the "
        "readings were written down before and after the work. Two sites asked for a second visit.")
RIGHT = ("In the second half most of the time went into travel. Three visits fell on the same day, so one of them was moved. "
         "The customer agreed, and nothing was left undone. January looks calmer.")


def _picture():
    a = np.full((842, 595, 3), (250, 244, 236), np.uint8)
    for x, y, c in ((120, 200, (225, 235, 210)), (430, 520, (205, 225, 245)), (260, 700, (240, 215, 215))):
        cv2.circle(a, (x, y), 130, c, -1, cv2.LINE_AA)
    return cv2.imencode(".jpg", a)[1].tobytes()


def _busy(path, picture=True, table=True, columns=True, pages=1) -> str:
    """Background picture + heading + ruled 5 × 4 table + two columns of text."""
    d = fitz.open()
    for _ in range(pages):
        p = d.new_page(width=595, height=842)
        if picture:
            p.insert_image(p.rect, stream=_picture())
        p.insert_text((50, 70), "Service report", fontsize=22, fontname="hebo", color=(.1, .2, .4))
        if table:
            xs, ys = [50, 170, 290, 400, 545], [115 + i * 26 for i in range(6)]
            p.draw_rect(fitz.Rect(50, 115, 545, 141), fill=(.8, .87, .95), color=None)
            for x in xs:
                p.draw_line((x, ys[0]), (x, ys[-1]), width=.8)
            for y in ys:
                p.draw_line((xs[0], y), (xs[-1], y), width=.8)
            for r, row in enumerate(TABLE):
                for c, t in enumerate(row):
                    p.insert_text((xs[c] + 6, ys[r] + 17), t, fontsize=10.5, fontname="hebo" if r == 0 else "helv")
        if columns:
            for x0, t in ((50, LEFT), (308, RIGHT)):
                assert p.insert_textbox(fitz.Rect(x0, 275, x0 + 237, 500), t, fontsize=11, fontname="helv", lineheight=1.35) > 0
        else:
            assert p.insert_textbox(fitz.Rect(50, 275, 545, 500), LEFT + " " + RIGHT, fontsize=11, fontname="helv",
                                    lineheight=1.35) > 0
    d.save(str(path))
    return str(path)


def _root(path):
    from lxml import etree
    return etree.fromstring(zipfile.ZipFile(path).read("word/document.xml"))


def _words(el) -> list:
    out = []
    for p in el.iter(W + "p"):
        t = "".join((x.text or "") if x.tag == W + "t" else " " for x in p.iter(W + "t", W + "br")
                    if next(a for a in x.iterancestors(W + "p")) is p)
        out += t.split()
    return sorted(out)


def _pdf_words(path) -> list:
    with fitz.open(path) as d:
        return sorted(w[4] for p in d for w in p.get_text("words"))


def _boxes(root) -> list:
    out = []
    for a in root.iter(WP + "anchor"):
        if next(a.iter(WPS + "txbx"), None) is None:
            continue
        x, y = (int(e.text) / 12700 for e in a.iter(WP + "posOffset"))
        e = a.find(WP + "extent")
        out.append(fitz.Rect(x, y, x + int(e.get("cx")) / 12700, y + int(e.get("cy")) / 12700))
    return out


def _behind(root) -> list:
    return [a for a in root.iter(WP + "anchor") if a.get("behindDoc") == "1"]


# ------------------------------------------------------------------ exact layout
def test_exact_keeps_every_word_once_the_picture_behind_and_a_real_table(tmp_path):
    src = _busy(tmp_path / "a.pdf")
    root = _root(pcv.pdf_to_docx(src, str(tmp_path / "a.docx"), layout="exact"))
    assert _words(root) == _pdf_words(src)
    assert len(_behind(root)) == 1
    tables = list(root.iter(W + "tbl"))
    assert len(tables) == 1
    rows = [["".join(t.text for t in c.iter(W + "t")).strip() for c in r.iter(W + "tc")] for r in tables[0].iter(W + "tr")]
    assert rows == TABLE
    pos = tables[0].find(f"{W}tblPr/{W}tblpPr")
    assert abs(int(pos.get(W + "tblpX")) / 20 - 50) < 1 and abs(int(pos.get(W + "tblpY")) / 20 - 115) < 1
    size = root.find(f".//{W}pgSz")
    assert (int(size.get(W + "w")), int(size.get(W + "h"))) == (11900, 16840)


def test_exact_text_boxes_lie_where_the_text_was_and_never_on_each_other(tmp_path):
    src = _busy(tmp_path / "a.pdf")
    boxes = _boxes(_root(pcv.pdf_to_docx(src, str(tmp_path / "a.docx"), layout="exact")))
    assert len(boxes) == 3                                              # the heading and one box for each column
    for i, a in enumerate(boxes):
        assert not any((a & b).get_area() > 1 for b in boxes[i + 1:])
    heading = min(boxes, key=lambda r: r.y0)
    assert abs(heading.x0 - 50) < 1.5 and heading.y0 < 70 < heading.y1
    assert sorted(round(b.x0 / 10) for b in boxes if b is not heading) == [5, 31]


def test_the_background_has_no_text_and_no_table_lines_left(tmp_path):
    src = _busy(tmp_path / "a.pdf")
    out = pcv.pdf_to_docx(src, str(tmp_path / "a.docx"), layout="exact")
    z = zipfile.ZipFile(out)
    img = cv2.imdecode(np.frombuffer(z.read(next(n for n in z.namelist() if n.startswith("word/media/"))), np.uint8), 0)
    assert img.min() > 150                                              # (letters and lines are far darker)
    assert img.std() > 2                                                # (and the picture itself is there)


def test_cells_that_are_joined_stay_joined(tmp_path):
    d = fitz.open()
    p = d.new_page(width=595, height=842)
    p.insert_image(p.rect, stream=_picture())
    for y in (100, 130, 160, 190):
        p.draw_line((50, y), (450, y))
    for x, y0 in ((50, 100), (250, 130), (350, 130), (450, 100)):
        p.draw_line((x, y0), (x, 190))
    for x, y, t in ((60, 120, "Joined heading"), (60, 150, "one"), (260, 150, "two"), (360, 150, "three"), (60, 180, "four"),
                    (260, 180, "five"), (360, 180, "six")):
        p.insert_text((x, y), t, fontsize=11)
    d.save(tmp_path / "j.pdf")
    root = _root(pcv.pdf_to_docx(str(tmp_path / "j.pdf"), str(tmp_path / "j.docx"), layout="exact"))
    first = next(root.iter(W + "tr"))
    assert len(list(first.iter(W + "tc"))) == 1 and first.find(f".//{W}gridSpan").get(W + "val") == "3"
    assert _words(root) == _pdf_words(tmp_path / "j.pdf")


# ------------------------------------------------------------------ flowing
def test_flowing_makes_real_columns_and_keeps_the_picture_behind(tmp_path):
    src = _busy(tmp_path / "a.pdf")
    root = _root(pcv.pdf_to_docx(src, str(tmp_path / "a.docx"), layout="flow"))
    assert _words(root) == _pdf_words(src) and len(_behind(root)) == 1 and not _boxes(root)
    sections = list(root.iter(W + "sectPr"))
    assert [s.find(W + "cols").get(W + "num") for s in sections] == ["1", "2"]
    assert sections[1].find(W + "type").get(W + "val") == "continuous"
    paras = ["".join(t.text for t in p.iter(W + "t")) for p in root.iter(W + "p")]
    a, b = (next(i for i, t in enumerate(paras) if s in t) for s in ("The visits in the first half", "In the second half most"))
    assert a < b and paras[a].split() == LEFT.split() and paras[b].split() == RIGHT.split()     # (no Enter per line)
    body = [p for p in root.iter(W + "p") if "The visits in the first half" in "".join(t.text for t in p.iter(W + "t"))][0]
    assert not list(body.iter(W + "br"))


def test_a_page_too_tangled_to_flow_is_converted_as_before(tmp_path):
    """Boxes that lap over each other sideways have no reading order in columns."""
    d = fitz.open()
    p = d.new_page(width=595, height=842)
    p.insert_image(p.rect, stream=_picture())
    for i in range(8):
        p.insert_textbox(fitz.Rect(40 + i * 45, 100 + i * 25, 190 + i * 45, 190 + i * 25), "one two three four five six seven "
                         "eight nine ten", fontsize=11)
    d.save(tmp_path / "t.pdf")
    out = pcv.pdf_to_docx(str(tmp_path / "t.pdf"), str(tmp_path / "t.docx"), layout="flow")
    assert os.path.getsize(out) > 2000


# ------------------------------------------------------------------ automatic
def test_automatic_takes_exact_only_for_a_picture_with_a_table_or_columns(tmp_path):
    def way(name, **kw):
        with fitz.open(_busy(tmp_path / f"{name}.pdf", **kw)) as d:
            return dl.way(d, 0, False, "auto")
    assert way("all") == "exact"
    assert way("columns", table=False) == "exact"
    assert way("table", columns=False) == "exact"
    assert way("text on a picture", table=False, columns=False) == ""
    assert way("no picture", picture=False) == ""


def test_a_plain_page_comes_out_exactly_as_before(tmp_path, monkeypatch):
    src = _busy(tmp_path / "p.pdf", picture=False, table=False, columns=False)
    monkeypatch.setattr(dl, "Writer", lambda *a: pytest.fail("a plain page isn't for the new way"))
    root = _root(pcv.pdf_to_docx(src, str(tmp_path / "p.docx")))
    assert "Service" in _words(root) and not _boxes(root)


def test_pages_of_both_kinds_stay_in_order_each_with_its_own_size(tmp_path):
    d = fitz.open()
    d.new_page(width=595, height=842).insert_text((72, 100), "First typed page.", fontsize=14)
    with fitz.open(_busy(tmp_path / "b.pdf")) as b:
        d.insert_pdf(b)
    d.new_page(width=842, height=595).insert_text((72, 100), "Third typed page.", fontsize=14)
    d.save(tmp_path / "m.pdf")
    seen = []
    out = pcv.pdf_to_docx(str(tmp_path / "m.pdf"), str(tmp_path / "m.docx"), progress=lambda f, label="": seen.append((f, label)))
    root = _root(out)
    text = " ".join(t.text for t in root.iter(W + "t"))
    assert text.index("First typed") < text.index("Service report") < text.index("Third typed")
    assert len(_behind(root)) == 1 and _words(root) == _pdf_words(tmp_path / "m.pdf")
    sizes = [int(s.find(W + "pgSz").get(W + "w")) for s in root.iter(W + "sectPr")]
    assert abs(sizes[1] - 11900) < 30 and abs(sizes[-1] - 16840) < 30
    ids = [e.get("id") for e in root.iter(WP + "docPr")]
    assert len(ids) == len(set(ids))
    assert [f for f, _l in seen] == sorted(f for f, _l in seen) and seen[-1][0] == 1.0
    assert any("of 3" in label for _f, label in seen)


def test_a_page_larger_than_word_allows_is_made_smaller(tmp_path):
    d = fitz.open()
    p = d.new_page(width=1700, height=2400)
    p.insert_text((100, 200), "A very large sheet", fontsize=60)
    d.save(tmp_path / "big.pdf")
    size = _root(pcv.pdf_to_docx(str(tmp_path / "big.pdf"), str(tmp_path / "big.docx"), layout="exact")).find(f".//{W}pgSz")
    w, h = int(size.get(W + "w")), int(size.get(W + "h"))
    assert max(w, h) <= 31680 and abs(w / h - 1700 / 2400) < 0.01


# ------------------------------------------------------------------ scans
EN = ["The committee met on Monday to look at the plans for the hall,", "and everyone agreed that the roof needs some work before",
      "the winter. The money is kept aside for it now, not later in the", "year, and please send your share to the office soon."]


def _letters(words) -> list:
    """The words without their commas and stops: whether the reader sees one hangs on a pixel."""
    return sorted(w for w in (re.sub(r"\W", "", w) for w in words) if w)


def _letter(path, lines, font="Inter-Regular.ttf", border=True):
    """A scanned letter, with a woven border and a round emblem like the owner's."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1240, 1754), (249, 246, 236) if border else "white")
    d = ImageDraw.Draw(img)
    if border:
        for k, c in ((40, (150, 40, 45)), (60, (30, 50, 80))):
            d.rectangle((k, k, 1239 - k, 1753 - k), outline=c, width=12)
        d.ellipse((520, 110, 720, 310), outline=(30, 50, 80), width=10, fill=(214, 160, 70))
    f = ImageFont.truetype(os.path.join(os.path.dirname(__file__), "..", "assets", "fonts", font), 34)
    for i, t in enumerate(lines):
        d.text((150, 480 + 56 * i), t, font=f, fill=(15, 15, 20))
    img.save(str(path), dpi=(150, 150))
    return str(path)


@needs_eng
def test_a_decorated_scan_becomes_one_page_that_looks_the_same(tmp_path):
    src = _letter(tmp_path / "letter.png", EN)
    root = _root(pcv.pdf_to_docx(src, str(tmp_path / "l.docx"), languages=["eng"]))
    assert _letters(_words(root)) == _letters(" ".join(EN).split())                 # every word, and no junk from the border
    assert len(_behind(root)) == 1 and len(_boxes(root)) == 1
    z = zipfile.ZipFile(tmp_path / "l.docx")
    img = cv2.imdecode(np.frombuffer(z.read(next(n for n in z.namelist() if n.startswith("word/media/"))), np.uint8), 0)
    k = img.shape[1] / 1240
    assert img[int(470 * k):int(720 * k), int(140 * k):int(1100 * k)].min() > 170       # the letters are off the paper
    assert img[int(200 * k), int(50 * k)] < 110                                       # the border is still there


@needs_eng
def test_a_decorated_scan_flows_when_asked(tmp_path):
    src = _letter(tmp_path / "letter.png", EN)
    root = _root(pcv.pdf_to_docx(src, str(tmp_path / "l.docx"), languages=["eng"], layout="flow"))
    paras = [t for t in ("".join(x.text for x in p.iter(W + "t")) for p in root.iter(W + "p")) if t.strip()]
    assert len(paras) == 1 and _letters(paras[0].split()) == _letters(" ".join(EN).split()) and len(_behind(root)) == 1


@needs_eng
def test_a_plain_scan_still_goes_the_old_way_and_exact_on_request(tmp_path):
    src = _letter(tmp_path / "plain.png", EN, border=False)
    assert not _boxes(_root(pcv.pdf_to_docx(src, str(tmp_path / "a.docx"), languages=["eng"])))
    root = _root(pcv.pdf_to_docx(src, str(tmp_path / "b.docx"), languages=["eng"], layout="exact"))
    assert len(_boxes(root)) == 1 and _letters(_words(root)) == _letters(" ".join(EN).split())


@needs_eng
def test_the_ocr_tools_word_file_is_as_good(tmp_path):
    src = _letter(tmp_path / "letter.png", EN)
    root = _root(pcv.scan_to_docx(src, str(tmp_path / "o.docx"), ["eng"]))
    assert _letters(_words(root)) == _letters(" ".join(EN).split()) and len(_behind(root)) == 1


@needs_ben
def test_bengali_gets_its_size_in_word(tmp_path):
    from udp import ocr
    from .test_phase96 import INDIC_PAGES, _indic_page
    font, paras = INDIC_PAGES["ben"]
    cv2.imwrite(str(tmp_path / "b.png"), cv2.cvtColor(_indic_page(paras, font), cv2.COLOR_RGB2BGR))
    root = _root(ocr.ocr_to_docx(str(tmp_path / "b.png"), str(tmp_path / "b.docx"), ["ben", "eng"]))
    runs = [r for r in root.iter(W + "r") if re.search("[\u0980-\u09ff]", "".join(t.text or "" for t in r.iter(W + "t")))]
    assert runs
    for r in runs:                                                      # (Word takes Bengali's size from szCs, not sz)
        assert r.find(f"{W}rPr/{W}szCs").get(W + "val") == r.find(f"{W}rPr/{W}sz").get(W + "val")


# ------------------------------------------------------------------ found while trying to break it
def test_three_columns_close_together_stay_three(tmp_path):
    """The gap between the columns is hardly wider than the letters are tall: their lines were read as one line."""
    d = fitz.open()
    p = d.new_page(width=595, height=842)
    p.insert_image(p.rect, stream=_picture())
    for i in range(3):
        assert p.insert_textbox(fitz.Rect(40 + i * 175, 150, 200 + i * 175, 480), LEFT, fontsize=10, fontname="tiro", align=3) > 0
    d.save(tmp_path / "c.pdf")
    root = _root(pcv.pdf_to_docx(str(tmp_path / "c.pdf"), str(tmp_path / "c.docx"), layout="flow"))
    assert [s.find(W + "cols").get(W + "num") for s in root.iter(W + "sectPr")] == ["3"]
    paras = [t for t in ("".join(x.text or "" for x in p.iter(W + "t")) for p in root.iter(W + "p")) if t.strip()]
    assert len(paras) == 3 and all(t.split() == LEFT.split() for t in paras)
    boxes = _boxes(_root(pcv.pdf_to_docx(str(tmp_path / "c.pdf"), str(tmp_path / "e.docx"), layout="exact")))
    assert sorted(round(b.x0) for b in boxes) == [40, 215, 390]


def test_a_page_turned_upright_by_the_pdf_is_upright_in_word(tmp_path):
    d = fitz.open()
    p = d.new_page(width=842, height=595)
    for i in range(3):
        p.insert_text((60 + i * 20, 540), f"Written sideways, shown upright {i}", fontsize=12, rotate=90)
    p.set_rotation(90)
    d.save(tmp_path / "t.pdf")
    root = _root(pcv.pdf_to_docx(str(tmp_path / "t.pdf"), str(tmp_path / "t.docx"), layout="exact"))
    assert _words(root).count("upright") == 3 and root.find(f".//{W}pgSz").get(W + "w") == "11900"


def test_a_raised_letter_and_a_link_are_kept(tmp_path):
    d = fitz.open()
    p = d.new_page()
    p.insert_htmlbox(fitz.Rect(60, 60, 400, 120), "<p>Area 12 m<sup>2</sup> of the hall</p>")
    p.insert_text((60, 200), "Our page", fontsize=12)
    p.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(58, 186, 120, 204), "uri": "https://example.com/a"})
    d.save(tmp_path / "s.pdf")
    root = _root(pcv.pdf_to_docx(str(tmp_path / "s.pdf"), str(tmp_path / "s.docx"), layout="exact"))
    up = [r for r in root.iter(W + "r") if "".join(t.text or "" for t in r.iter(W + "t")).strip() == "2"]
    assert int(up[0].find(f"{W}rPr/{W}position").get(W + "val")) > 2
    assert len(list(root.iter(W + "hyperlink"))) == 1
    assert "https://example.com/a" in zipfile.ZipFile(tmp_path / "s.docx").read("word/_rels/document.xml.rels").decode()


def _scan_with(path, draw):
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1240, 1754), (252, 252, 250))
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(os.path.join(os.path.dirname(__file__), "..", "assets", "fonts", "Inter-Regular.ttf"), 32)
    for i in range(12):
        d.text((130, 250 + i * 54), "Every machine was cleaned and set again, and the readings", font=f, fill=(20, 20, 20))
    draw(d, f)
    img.save(str(path), dpi=(150, 150))
    return str(path)


@needs_eng
def test_a_signature_and_specks_are_no_decoration_but_a_ruled_table_is(tmp_path):
    from udp.ocr import _as_pdf

    def sign(d, _f):
        d.line([(800 + i * 4, 1300 + int(40 * np.sin(i / 3) * np.cos(i / 9))) for i in range(90)], fill=(20, 30, 120), width=5)

    def specks(d, _f):
        r = np.random.RandomState(1)
        for _ in range(250):
            x, y = r.randint(1240), r.randint(1754)
            d.ellipse((x, y, x + 3, y + 3), fill=(60, 60, 60))
        d.rectangle((0, 0, 18, 1754), fill=(30, 30, 30))

    def table(d, f):
        for i in range(4):
            d.line((130, 1100 + i * 70, 1110, 1100 + i * 70), fill=(0, 0, 0), width=3)
        for x in (130, 450, 800, 1110):
            d.line((x, 1100, x, 1310), fill=(0, 0, 0), width=3)
        for i in range(3):
            for j, x in enumerate((150, 470, 820)):
                d.text((x, 1115 + i * 70), f"{('Name', 'Machine', 'Visits')[j]} {i + 1}", font=f, fill=(10, 10, 10))
    ways = {}
    for name, fn in (("sign", sign), ("specks", specks), ("table", table)):
        pdf, _tmp = _as_pdf(_scan_with(tmp_path / f"{name}.png", fn))
        with fitz.open(pdf) as d:
            ways[name] = dl.way(d, 0, True, "auto")
    assert ways == {"sign": "", "specks": "", "table": "exact"}
    words = _words(_root(pcv.pdf_to_docx(str(tmp_path / "table.png"), str(tmp_path / "t.docx"), languages=["eng"])))
    for t in ("Name", "Machine", "Visits", "1", "2", "3"):                # (the reader gave some of them twice)
        assert words.count(t) == 3, (t, words)


def test_a_good_line_is_never_read_again():
    """The owner's letter: the boxes of two neighbours reach into each other; read once more, the line turned into junk."""
    ln = {"rect": [972, 1087, 1119, 1126], "words": [{"t": "মাথায়", "x": [972, 1093], "b": 0}, {"t": "আমি", "x": [1068, 1119], "b": 0}]}
    assert dl._once(ln, None, 1.0, ["ben"]) is ln


# ------------------------------------------------------------------ the window
def test_the_choice_is_shown_for_word_only_and_reaches_the_job(qapp_85, page, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import pdf_page
    fr = page.show_tool("from")
    fr.open_path(_busy(tmp_path / "order.pdf"))
    qapp_85.processEvents()
    fr.fmt.setCurrentIndex(fr.fmt.findData("docx"))
    assert fr.layout_mode.isVisibleTo(fr) and fr.layout_mode.currentData() == "auto" and fr.layout_note.text()
    assert len(fr.layout_mode.toolTip()) <= 45
    sent = {}
    monkeypatch.setattr(pdf_page.pdf_jobs, "run", lambda name, **kw: sent.update(name=name, **kw) or kw["out"])
    notes = set()
    for mode in ("exact", "flow", "auto"):
        fr.layout_mode.setCurrentIndex(fr.layout_mode.findData(mode))
        notes.add(fr.layout_note.text())
        sent.clear()
        fr.go.click()
        for _ in range(200):
            qapp_85.processEvents()
            if fr.go.isEnabled() and sent:
                break
            import time
            time.sleep(0.01)
        assert sent["name"] == "pdf_to_docx" and sent["layout"] == mode
    assert len(notes) == 3
    fr.fmt.setCurrentIndex(fr.fmt.findData("xlsx"))
    assert not fr.layout_mode.isVisibleTo(fr) and not fr.layout_note.isVisibleTo(fr)


# ------------------------------------------------------------------ opened by another program
def _soffice():
    return shutil.which("soffice") or pcv.soffice_exe()


@pytest.mark.skipif(not _soffice(), reason="LibreOffice isn't installed here")
@pytest.mark.parametrize("layout", ["exact", "flow"])
def test_opened_with_libreoffice_it_is_one_page_and_nothing_overlaps(tmp_path, layout):
    src = _busy(tmp_path / "a.pdf")
    out = pcv.pdf_to_docx(src, str(tmp_path / "a.docx"), layout=layout)
    (tmp_path / "o").mkdir()
    subprocess.run([_soffice(), "--headless", f"-env:UserInstallation=file:///{(tmp_path / 'lo').as_posix().lstrip('/')}",
                    "--convert-to", "pdf", "--outdir", str(tmp_path / "o"), out], check=True, capture_output=True, timeout=180)
    with fitz.open(tmp_path / "o" / "a.pdf") as d, fitz.open(src) as s:
        assert d.page_count == 1
        got, want = d[0].get_text("words"), s[0].get_text("words")
        assert sorted(w[4] for w in got) == sorted(w[4] for w in want)
        for i, a in enumerate(got):                                     # (no word on another)
            ra = fitz.Rect(a[:4]) + (1, 3, -1, -3)
            assert not any((ra & (fitz.Rect(b[:4]) + (1, 3, -1, -3))).get_area() > 2 for b in got[i + 1:])
        if layout == "exact":                                           # (each word within a few points of its place)
            for w in want:
                assert min(abs(w[0] - g[0]) + abs(w[3] - g[3]) for g in got if g[4] == w[4]) < 5, w
