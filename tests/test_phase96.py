"""Phase 96 – PDF Tools and scanning (the owner's list of 24 Nov, from a photo of a printed page): a photographed page
made flat and evenly lit like a scan; faint words kept; honest recovery of damaged words (never invented); bullets
and languages in the text reader; scans to Word as real text; the scan window remembering its choices."""
import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from udp import docscan as ds
from udp import dewarp
from udp.tools import resource_path

WORDS = ("the court may grant a temporary injunction where any property in dispute is in danger of being wasted "
         "damaged or alienated by any party to the suit or wrongfully sold in execution of a decree").split()


def _font(size):
    """The app's own font – there on every PC. (Phase 132: it looked for "Arial.ttf", Windows has "arial.ttf": the page
    was drawn with Pillow's 10-pixel letters there, whatever `size` said.)"""
    return ImageFont.truetype(str(resource_path("assets/fonts/Inter-Regular.ttf")), size)


def page_of_text(w=1400, h=1900, size=30, lines=30, faint_from=None):
    """A white page with lines of text (BGR). faint_from: x where the ink turns light grey (a worn corner)."""
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    f = _font(size)
    y = 120
    for i in range(lines):
        words = [WORDS[(i * 7 + k) % len(WORDS)] for k in range(12)]
        d.text((100, y), " ".join(words), fill=(20, 20, 20), font=f)
        y += int(size * 1.7)
    a = np.array(img)[:, :, ::-1].copy()
    if faint_from is not None:
        part = a[:, faint_from:]
        a[:, faint_from:] = np.where(part < 128, 175, part)
    return a


def bend(img, amount=28.0):
    """The page photographed curved: each column moved up or down along a smooth bow (more at the top)."""
    h, w = img.shape[:2]
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    u = xs / w
    dy = amount * (np.sin(np.pi * u) - 0.5) * (1.2 - ys / h)
    return cv2.remap(img, xs, ys + dy.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _slopes(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    lines, _ch = dewarp.textlines(g)
    return lines, [abs(np.polyfit(p[:, 0], p[:, 1], 2)[0]) * img.shape[1] ** 2 for p in lines]


def test_a_curved_photo_is_made_flat_and_a_flat_page_is_left_alone():
    flat = page_of_text()
    info = {}
    assert dewarp.flatten(flat, info) is flat and not info["used"]           # (nothing to do: the same picture)
    curved = bend(flat)
    lines, bow = _slopes(curved)
    assert len(lines) >= 25 and np.median(bow) > 10                          # (each line bows by >10 px)
    info = {}
    out = dewarp.flatten(curved, info)
    assert info["used"] and out.shape == curved.shape
    lines2, bow2 = _slopes(out)
    assert len(lines2) >= 25 and np.median(bow2) < 0.25 * np.median(bow)     # (straight again)


def test_a_page_without_text_or_with_few_lines_is_left_alone():
    photo = np.full((900, 700, 3), 128, np.uint8)
    cv2.circle(photo, (350, 450), 200, (30, 90, 200), -1)
    assert dewarp.flatten(photo) is photo
    few = bend(page_of_text(lines=3))
    assert dewarp.flatten(few) is few


def test_a_sharp_shadow_leaves_no_blots_and_faint_words_stay_whole():
    page = page_of_text(faint_from=900)
    mult = np.ones(page.shape[:2], np.float32)
    mult[1300:, 700:] = 0.45                                                  # (a hand's shadow: a hard edge,
    mult = cv2.GaussianBlur(mult, (0, 0), 3)                                  #  softened a little, as light is)
    shadow = (page.astype(np.float32) * mult[:, :, None]).astype(np.uint8)
    out = ds.apply_preset(shadow, "ocr")
    g = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (page.shape[1], page.shape[0]), interpolation=cv2.INTER_AREA)
    ink = g < 128
    blank = ink[1300 + 10:, 700:][:, :]                                         # (inside the shadow)
    rows = ink[1300:, 700:].mean(axis=1)
    clean = cv2.cvtColor(ds.apply_preset(page, "ocr"), cv2.COLOR_BGR2GRAY)
    clean = cv2.resize(clean, (page.shape[1], page.shape[0]), interpolation=cv2.INTER_AREA) < 128
    assert rows.max() < 1.3 * clean[1300:, 700:].mean(axis=1).max()             # (no black band: like clean text)
    assert ink[1300:, 700:].mean() < 1.3 * clean[1300:, 700:].mean()             # (no blots)
    ref = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY) < 128
    faint = ink[:1250, 920:1350].mean()
    assert faint > 0.5 * (cv2.cvtColor(page_of_text(), cv2.COLOR_BGR2GRAY)[:1250, 920:1350] < 128).mean()
    del blank, ref


def test_the_scan_page_flattens_by_itself_and_can_be_turned_off(tmp_path):
    src = tmp_path / "photo.png"
    cv2.imwrite(str(src), bend(page_of_text()))
    info = {}
    ds.render(ds.Page(src=str(src), preset="auto"), info=info)
    assert info["flattened"] is True
    info = {}
    ds.render(ds.Page(src=str(src), preset="auto", flatten=False), info=info)
    assert "flattened" not in info
    assert ds.Page(src="x").flatten is True and "flatten" in ds.Page(src="x").to_dict()


# ------------------------------------------------------------------ honest recovery (restore.py)
def _speller(words, pairs):
    """A small speller with a fixed word list and word pairs (the app's Speller class, its lists given here)."""
    from udp import spelling
    sp = spelling.Speller.__new__(spelling.Speller)
    sp.counts = dict(words)
    sp.pairs = {k: v for k, v in pairs.items()}
    sp.sounds, sp.mine, sp.ignored, sp.full = {}, set(), set(), True
    sp._n1 = float(sum(sp.counts.values()))
    sp._n2 = float(sum(sp.pairs.values()) or 1)
    return sp


WORDS_EN = {"the": 2_000_000_000, "and": 1_500_000_000, "his": 300_000_000, "a": 1_000_000_000,
            "such": 90_000_000, "suit": 5_000_000, "in": 900_000_000, "india": 9_000_000, "aud": 600_000,
            "compensated": 2_000_000, "compensate": 2_500_000, "adequately": 3_000_000, "by": 400_000_000,
            "be": 500_000_000, "cannot": 60_000_000, "defrauding": 200_000, "creditors": 900_000, "to": 2e9,
            "rule": 40_000_000, "of": 2e9, "where": 300_000_000, "defendant": 4_000_000, "court": 30_000_000,
            "end": 80_000_000, "irreparable": 400_000, "injury": 9_000_000, "maces": 20_000, "mom": 9_000_000,
            "me": 500_000_000, "eon": 30_000, "partition": 3_000_000, "what": 600_000_000, "is": 1e9,
            "an": 6e8, "interim": 3_000_000, "injunction": 2_000_000, "injunctions": 800_000,
            "threatens": 3_000_000}
PAIRS_EN = {"suit in": 40_000, "what is": 9_000_000, "such a": 30_000_000, "a suit": 300_000,
            "adequately compensated": 90_000, "compensated by": 400_000, "be adequately": 200_000,
            "and the": 9e8, "injunctions and": 2_000, "of the": 9e8, "the defendant": 2_000_000,
            "defrauding his": 300, "his creditors": 60_000, "rule 2": 80_000, "an interim": 400_000,
            "irreparable injury": 90_000}


@pytest.fixture
def rs():
    from udp import restore
    return restore.Restorer(_speller(WORDS_EN, PAIRS_EN))


def test_misread_words_are_restored_only_when_one_answer_is_clear(rs):
    from udp import restore
    j = rs.judge("compenseted", "adequately", "by")
    assert j["status"] == "restored" and j["text"] == "compensated" and j["was"] == "compenseted"
    assert rs.judge("tne", "", "defendant")["text"] == "the"
    assert rs.judge("nis", "defrauding", "creditors")["text"] == "his"
    assert rs.judge("aiid", "injunctions", "")["text"] == "and"                 # (ii read for n)
    assert rs.judge("suitin", "partition", "India")["text"] == "suit in"       # (two words run together)
    assert rs.judge("8", "such", "")["text"] == "a"                             # ("such 8" – a lone a misread)
    assert rs.judge("\\Irreparable", "3.", "Injury")["text"] == "Irreparable"   # (a stray mark stuck to it)
    assert rs.judge("Rute", "XXXIX,", "2")["text"] == "Rule"                     # (t / l look alike)
    # never invented: a word far from anything is kept as read and marked, not replaced
    j = rs.judge("Jogendra", "", "")
    assert j["status"] == "doubtful" and j["text"] == "Jogendra"
    for ok in ("94(c)", "&(e)", "1908", "(CPC).", "XXXIX,", "&", "A4", "21st"):
        assert rs.judge(ok)["status"] == "read", ok
    assert restore.is_junk("|") and restore.is_junk("=>") and restore.is_junk("nlkx")


def test_the_readers_noise_is_never_passed_on_as_text(rs):
    from udp import restore
    raw = ["Where tne defendant threatens", "ie x extiillce", "s maces mom mO eon nlk", "|",
           "the injury cannot be adequately compenseted by"]
    lines = [{"text": t, "words": [{"text": w, "score": 1.0} for w in t.split()]} for t in raw]
    out = restore.restore_lines(lines, rs)
    texts = [ln["text"] for ln in out]
    assert texts[0] == "Where the defendant threatens"
    assert texts[1] == texts[2] == restore.UNREADABLE                            # (noise – real words or not)
    assert texts[-1].endswith("compensated by")
    assert "extiillce" not in " ".join(texts) and "nlk" not in " ".join(texts)
    c = restore.summary(out)
    assert c["restored"] == 2 and c["unreadable"] >= 8


def test_bullets_read_as_letters_are_put_back():
    from udp import restore
    raw = ["e", "Section 94 of CPC: This section", "© Where any property", "o Where the defendant", "e"]
    lines = [{"text": t, "words": [{"text": w, "score": 1.0} for w in t.split()]} for t in raw]
    out = restore.bullets(lines)
    assert [ln["text"] for ln in out] == ["• Section 94 of CPC: This section", "• Where any property",
                                         "◦ Where the defendant"]


def test_a_word_under_a_black_spot_is_completed_only_when_clear_and_never_guessed(rs):
    from udp import restore
    # "be adequately compen█████ by": the reader saw "compen" – its box stops where the spot begins
    spot = [(395, 0, 90, 40)]
    words = [{"text": "be", "box": (40, 5, 72, 35)}, {"text": "adequately", "box": (88, 5, 248, 35)},
             {"text": "compen", "box": (264, 5, 392, 35)}, {"text": "by", "box": (500, 5, 532, 35)}]
    out = restore.mark_hidden([{"text": "", "words": [dict(w) for w in words]}], spot, rs, char_w=16)
    got = [(w["text"], w.get("status")) for w in out[0]["words"]]
    assert ("compensated", "restored") in got and out[0]["words"][2]["hidden"] and \
        out[0]["words"][2]["was"] == "compen"
    # whole words under the spot, never read: one "[hidden]" in their place – never guessed
    words2 = [{"text": "the", "box": (300, 5, 350, 35)}, {"text": "by", "box": (500, 5, 532, 35)}]
    out2 = restore.mark_hidden([{"text": "", "words": words2}], spot, rs, char_w=16)
    assert [w["text"] for w in out2[0]["words"]] == ["the", restore.HIDDEN, "by"]
    # a piece of a word next to the spot that fits no word: it is part of what is hidden – not passed on
    words3 = [{"text": "be", "box": (240, 5, 280, 35)}, {"text": "xq", "box": (300, 5, 392, 35)}]
    out3 = restore.mark_hidden([{"text": "", "words": words3}], spot, rs, char_w=16)
    assert [w["text"] for w in out3[0]["words"]] == ["be", restore.HIDDEN] and \
        out3[0]["words"][1]["was"] == "xq"
    gray = np.full((200, 600), 255, np.uint8)
    cv2.rectangle(gray, (300, 60), (480, 110), 0, -1)                            # (a black spot)
    cv2.putText(gray, "text", (20, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2)
    assert restore.blots(gray, 18) == [(300, 60, 181, 51)]


# ------------------------------------------------------------------ scans to Word as real text
def _document_picture(path):
    """A printed page as a picture: a heading, two paragraphs wrapped over several lines, two bullet points."""
    img = Image.new("RGB", (1700, 2200), "white")
    d = ImageDraw.Draw(img)
    f, fb = _font(34), _font(46)
    y = 140
    d.text((150, y), "Interim Injunction in Partition Suits", fill="black", font=fb)
    y += 110
    para = ("A partition suit seeks to divide joint property among co-owners. During the pendency of such a "
            "suit one of the parties might attempt to alienate or encumber the property in a manner that "
            "could prejudice the rights of others.")
    for chunk in (para, para.replace("A partition", "Another partition")):
        line = ""
        lines = []
        for word in chunk.split():                    # (wrapped by width, as a word processor does)
            if line and d.textlength(line + " " + word, font=f) > 1350:
                lines.append(line)
                line = word
            else:
                line = (line + " " + word).strip()
        lines.append(line)
        for ln in lines:
            d.text((150, y), ln, fill="black", font=f)
            y += 52
        y += 50
    for item in ("Where any property in dispute is in danger of being wasted",
                 "Where the defendant threatens to dispose of the property"):
        d.ellipse((165, y + 14, 181, y + 30), fill="black")
        d.text((210, y), item, fill="black", font=f)
        y += 70
    img.save(path)


def test_a_scan_goes_to_word_as_paragraphs_lists_and_a_heading_not_a_picture(tmp_path):
    import pymupdf
    from docx import Document

    from udp import ocr, pdf_convert
    if "eng" not in ocr.installed_languages():
        pytest.skip("English OCR data not installed here")
    pic = tmp_path / "page.png"
    _document_picture(pic)
    scan = tmp_path / "scan.pdf"
    src = pymupdf.open(str(pic))
    pymupdf.open("pdf", src.convert_to_pdf()).save(str(scan))
    out = pdf_convert.pdf_to_docx(str(scan), str(tmp_path / "scan.docx"), languages=["eng"])
    doc = Document(out)
    paras = [(p.style.name, p.text) for p in doc.paragraphs if p.text.strip()]
    assert not doc.inline_shapes                                                   # (no picture of the page)
    assert paras[0][0].startswith("Heading") and "Interim Injunction" in paras[0][1]
    body = [t for s, t in paras if s == "Normal"]
    assert len(body) == 2 and all(len(t) > 150 for t in body)                    # (no Enter after every line)
    items = [t for s, t in paras if s.startswith("List Bullet")]
    assert len(items) == 2 and items[0].startswith("Where any property") and "•" not in items[0]


# ------------------------------------------------------------------ PDF → Word: no Enter after every line
PARA = ("A partition suit seeks to divide joint property among co-owners. During the pendency of such a suit one of "
        "the parties might attempt to alienate or encumber the property in a manner that could prejudice the rights "
        "of others. ") * 2


def _text_pdf(path, width, x0=72, wordwise=False):
    """Two paragraphs wrapped by width (each line its own text object, or each word – justified legal text), and
    a two-line address whose line end is meant."""
    import pymupdf
    font = pymupdf.Font("tiro")

    def wrap(t):
        out, cur = [], ""
        for w in t.split():
            if cur and font.text_length(cur + " " + w, 12) > width:
                out.append(cur)
                cur = w
            else:
                cur = (cur + " " + w).strip()
        return out + [cur]
    doc = pymupdf.open()
    pg = doc.new_page()
    y = 90
    for para in (PARA, PARA.replace("A partition", "Another")):
        lines = wrap(para)
        for i, ln in enumerate(lines):
            if wordwise:
                ws = ln.split()
                total = sum(font.text_length(w, 12) for w in ws)
                gap = (width - total) / max(1, len(ws) - 1) if i < len(lines) - 1 else font.text_length(" ", 12)
                x = x0
                for w in ws:
                    pg.insert_text((x, y), w, fontsize=12, fontname="tiro")
                    x += font.text_length(w, 12) + gap
            else:
                pg.insert_text((x0, y), ln, fontsize=12, fontname="tiro")
            y += 18
        y += 16
    pg.insert_text((x0, y + 20), "Kolkata 700001", fontsize=12, fontname="tiro")
    pg.insert_text((x0, y + 38), "West Bengal, India", fontsize=12, fontname="tiro")
    doc.save(str(path))


@pytest.mark.parametrize("kind", ["ragged", "narrow column", "word by word"])
def test_pdf_to_word_flows_lines_into_paragraphs_and_keeps_meant_line_ends(tmp_path, kind):
    from docx import Document

    from udp import pdf_convert
    pdf = tmp_path / "t.pdf"
    _text_pdf(pdf, 250 if kind == "narrow column" else 440, x0=170 if kind == "narrow column" else 72,
              wordwise=kind == "word by word")
    out = pdf_convert.pdf_to_docx(str(pdf), str(tmp_path / "t.docx"))
    paras = [p for p in Document(out).paragraphs if p.text.strip()]
    assert len(paras) == 3
    for p in paras[:2]:
        assert "<w:br" not in p._p.xml                                           # (no Enter inside a paragraph)
        assert "co-owners. During the pendency" in p.text                         # (words with their spaces)
    assert paras[2].text.replace(" \n", "\n") == "Kolkata 700001\nWest Bengal, India"   # (the address keeps it)


def test_faint_ruled_lines_go_and_the_writing_over_them_and_dark_rules_stay():
    page = page_of_text(lines=20)
    clean = ds.apply_preset(page, "ocr")
    ruled = page.copy()
    h, w = ruled.shape[:2]
    for y in range(140, 1800, 51):                                              # (ruled paper, through the text)
        ruled[y:y + 3, :] = np.minimum(ruled[y:y + 3, :], 200)
    ruled[1500:1504, 100:1300] = 25                                             # (a dark rule: content)
    ruled[:, 1330:1333] = np.minimum(ruled[:, 1330:1333], 205)                  # (a scanner's streak)
    out = ds.apply_preset(ruled, "ocr")
    to = lambda im: cv2.resize(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY), (w, h), interpolation=cv2.INTER_AREA) < 128
    a, b = to(clean), to(out)
    rows = b.mean(axis=1)
    assert rows[1500:1504].max() > 0.6                                           # (the dark rule kept)
    b2 = b.copy()
    b2[1495:1510] = a[1495:1510]
    assert b2[:, 1320:1345].mean() < 0.02                                        # (the streak gone)
    same = (a == b2).mean()
    assert same > 0.985                                                          # (the text as without lines)
    ys = [y for y in range(140, 1480, 51)]
    blank_rows = [y for y in ys if a[y:y + 3, 1150:1300].mean() < 0.01]
    assert all(b2[y:y + 3, 1150:1300].mean() < 0.02 for y in blank_rows)        # (lines gone between words)


# ------------------------------------------------------------------ Hindi and Bengali as good as English (25 Nov)
AFF = """SET UTF-8
# group heads written as LibreOffice's Bengali file writes them ("2$")
SFX r Y 2$
SFX r 0 ের/i [^া]
SFX r 0 র া
SFX i Y 1
SFX i 0 ই .
PFX u Y 1
PFX u 0 অ .
"""
DIC = """10
বাঁটোয়ারা/r
সম্পত্তি/r
আদালত/r
মামলা/r
ভাগ
করা
হয়
জ্ঞান/u
পার
বেনা
"""


@pytest.fixture
def bn(tmp_path):
    from udp import hunspell_lite
    (tmp_path / "t.aff").write_text(AFF, encoding="utf-8")
    (tmp_path / "t.dic").write_text(DIC, encoding="utf-8")
    return hunspell_lite.Dictionary(str(tmp_path / "t.aff"), str(tmp_path / "t.dic"))


def test_the_dictionary_reader_knows_stems_endings_two_fold_endings_and_prefixes(bn):
    assert bn.known("সম্পত্তি") and bn.known("আদালতের") and bn.known("মামলার")
    assert bn.known("আদালতেরই")                                # (an ending on an ending: "ের/i" then "ই")
    assert bn.known("অজ্ঞান")                                  # (a prefix)
    assert not bn.known("আদালতর") and not bn.known("কববর") and not bn.known("সম্পত্তিই")


def test_hindi_and_bengali_words_are_restored_only_with_one_clear_answer(bn):
    from udp import restore as r
    got = r.judge_indic("বাটোয়ারা", bn)                        # (the reader lost the chandrabindu)
    assert got["status"] == "restored" and got["text"] == "বাঁটোয়ারা" and got["was"] == "বাটোয়ারা"
    assert r.judge_indic("সম্পত্তি।", bn)["status"] == "read"    # (a real word; the danda is punctuation)
    assert r.judge_indic("িসম্পত্তি", bn)["text"] == "সম্পত্তি"  # (a vowel sign can't start a word: a stray mark)
    assert r.judge_indic("সম্পত্তিr", bn)["text"] == "সম্পত্তি"  # (a Latin letter inside a Bengali word)
    assert r.judge_indic("ািং", bn)["status"] == "unreadable"   # (marks only – nothing to read)
    unknown = r.judge_indic("পারবে", bn)                         # (not in the list – kept exactly, marked)
    assert unknown["status"] == "doubtful" and unknown["text"] == "পারবে"
    assert r.judge_indic("১২৩", bn) is None and r.judge_indic("Court", bn) is None


def test_words_run_together_are_cut_only_when_the_cut_is_certain(bn):
    from udp import restore as r
    got = r.judge_indic("ভাগকরাহয়", bn)
    assert got["status"] == "restored" and got["text"] == "ভাগ করা হয়"
    assert r.split_indic("মামলানা", "beng", bn) == "মামলা না"
    # পার + বেনা are both listed – but "…না" may be the short word না after পারবে, a verb form the list lacks:
    # two readings, so no cut and nothing invented
    assert r.split_indic("পারবেনা", "beng", bn) is None


def test_a_rival_word_one_vowel_sign_away_stops_a_fix(tmp_path):
    from udp import hunspell_lite
    from udp import restore as r
    (tmp_path / "h.aff").write_text("SET UTF-8\n", encoding="utf-8")
    (tmp_path / "h.dic").write_text("3\nविभंजन\nविभाजन\nसंपत्ति\n", encoding="utf-8")
    hi = hunspell_lite.Dictionary(str(tmp_path / "h.aff"), str(tmp_path / "h.dic"))
    assert r.judge_indic("विभजन", hi)["status"] == "doubtful"        # (विभंजन or विभाजन? – not decided for the user)
    assert r.judge_indic("विभजन", hi)["text"] == "विभजन"
    assert r.judge_indic("संपत्ती", hi)["text"] == "संपत्ति"          # (ी ↔ ि, and no rival)


def test_indic_lists_and_bullets_are_recognised():
    from udp import ocr
    from udp import restore as r
    for text in ("১. আদালত", "(ক) আদালত", "१. न्यायालय", "९, न्यायालय", "(क) न्यायालय", "1. Court", "(a) Court"):
        assert ocr.LIST_NUM.match(text), text
    assert not ocr.LIST_NUM.match("न्यायालय का आदेश")
    got = r.bullets([{"words": [{"text": "e"}, {"text": "আদালত"}, {"text": "ভাগ"}]}])
    assert got[0]["words"][0]["text"] == "•"


def test_a_bullet_dot_the_reader_dropped_is_found_in_the_picture():
    from udp import restore as r
    g = np.full((200, 600), 235, np.uint8)
    cv2.circle(g, (60, 50), 7, 30, -1)                                  # (a bullet before the first line only)
    cv2.putText(g, "Where", (100, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 20, 3)
    cv2.putText(g, "Where", (100, 142), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 20, 3)
    lines = [{"text": "Where", "words": [{"text": "Where", "box": (100, 32, 210, 66)}]},
             {"text": "Where", "words": [{"text": "Where", "box": (100, 112, 210, 146)}]}]
    out = r.find_bullets(g, lines)
    assert out[0]["words"][0]["text"] == "•" and out[0]["words"][0]["status"] == "bullet"
    assert out[1]["words"][0]["text"] == "Where"                       # (nothing there: nothing added)
    stuck = r.bullets([{"words": [{"text": "•Where", "box": (0, 0, 60, 10)}, {"text": "any"}]}])
    assert [w["text"] for w in stuck[0]["words"]] == ["•", "Where", "any"]


def test_pieces_of_one_line_are_joined_but_lines_of_a_curved_photo_are_not():
    from udp import ocr
    assert ocr._one_row([0, 100, 300, 140], [320, 102, 600, 141])          # (side by side)
    assert ocr._one_row([0, 100, 900, 140], [400, 101, 700, 139])          # (the reader's overlapping pieces)
    assert not ocr._one_row([0, 100, 1000, 180], [0, 150, 1000, 190])      # (a tilted line over the next one)


def test_a_line_the_reader_returns_empty_is_read_in_halves(monkeypatch):
    from udp import ocr
    g = np.full((60, 900), 240, np.uint8)
    cv2.putText(g, "first half", (10, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 20, 3)
    cv2.putText(g, "second half", (520, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 20, 3)

    def fake(rgb, langs, tess):                                         # (nothing for the whole line, as the
        w = rgb.shape[1]                                                #  built-in reader did with a Bengali line)
        if w > 700:
            return []
        return [{"text": "piece", "words": [{"text": f"piece{w}", "score": 1.0, "box": (12, 12, w - 12, 50)}]}]
    monkeypatch.setattr(ocr, "_tess_lines", fake)
    got = ocr.read_strip(g, ["ben"], "", 30.0)
    assert len(got) == 2 and got[0]["box"][0] < got[1]["box"][0]
    assert got[1]["box"][0] >= got[0]["box"][2] and got[1]["box"][0] > 300   # (the right half's own places)


def _indic_page(text_paras, font_file):
    """A printed Hindi / Bengali page (RGB), drawn by Qt with the app's own Noto fonts (complex script shaping)."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from pathlib import Path

    from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication([])          # (a full one: later tests need widgets)
    path = Path(__file__).resolve().parents[1] / "assets" / "fonts" / font_file
    fam = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(path)))[0]
    w, h, size = 1240, 1754, 34
    img = QImage(w, h, QImage.Format_RGB888)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.setPen(QColor(20, 20, 20))
    f = QFont(fam)
    f.setPixelSize(size)
    p.setFont(f)
    fm = p.fontMetrics()
    y = 140
    for kind, text in text_paras:
        x0 = 150 if kind == "item" else 110
        line = ""
        for wd in text.split():
            t = (line + " " + wd).strip()
            if fm.horizontalAdvance(t) > w - 110 - x0 and line:
                p.drawText(x0, y, line)
                y += int(size * 1.6)
                line = wd
            else:
                line = t
        if line:
            p.drawText(x0, y, line)
            y += int(size * 1.6)
        y += size
    p.end()
    a = np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())[:, :w * 3].reshape(h, w, 3)
    return a.copy()


INDIC_PAGES = {
    "hin": ("NotoSansDevanagari.ttf",
            [("p", "विभाजन वाद में संयुक्त संपत्ति को सह-स्वामियों के बीच बाँटा जाता है और न्यायालय अस्थायी "
                   "निषेधाज्ञा दे सकता है। कोई भी पक्ष संपत्ति का स्वरूप नहीं बदल सकता और न्यायालय का आदेश मानना होगा।"),
             ("item", "१. न्यायालय संयुक्त संपत्ति का बँटवारा करता है।"), ("item", "२. निषेधाज्ञा अस्थायी हो सकती है।"),
             ("p", "वाद के पक्षों के बीच संपत्ति बाँटी जाती है और न्यायालय निर्णय देता है।")]),
    "ben": ("NotoSansBengali.ttf",
            [("p", "বাঁটোয়ারা মামলায় যৌথ সম্পত্তি সহ-মালিকদের মধ্যে ভাগ করা হয় এবং আদালত অন্তর্বর্তী নিষেধাজ্ঞা দিতে "
                   "পারে। কোনো পক্ষ সম্পত্তির চরিত্র পরিবর্তন করতে পারবে না এবং আদালতের আদেশ মানতে হবে।"),
             ("item", "১. আদালত যৌথ সম্পত্তি ভাগ করে দেয়।"), ("item", "২. নিষেধাজ্ঞা অন্তর্বর্তী হতে পারে।"),
             ("p", "মামলার পক্ষগুলোর মধ্যে সম্পত্তি ভাগ করা হয় এবং আদালত সিদ্ধান্ত দেয়।")]),
}


@pytest.mark.parametrize("code", ["hin", "ben"])
def test_a_hindi_or_bengali_scan_goes_to_word_as_its_own_paragraphs_and_list(tmp_path, code):
    import difflib

    import pymupdf
    from docx import Document

    from udp import ocr, pdf_convert
    if code not in ocr.installed_languages():
        pytest.skip(f"{code} OCR data not installed here")
    font, paras = INDIC_PAGES[code]
    rgb = _indic_page(paras, font)
    ok, png = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    scan = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_image(pymupdf.Rect(0, 0, 595, 842), stream=png.tobytes())   # (A4)
    doc.save(str(scan))
    out = pdf_convert.pdf_to_docx(str(scan), str(tmp_path / "scan.docx"), languages=[code, "eng"])
    got = [(p.style.name, p.text) for p in Document(out).paragraphs if p.text.strip()]
    assert [s for s, _t in got] == ["Normal", "List Number", "List Number", "Normal"]       # (no Enter per line)
    for (_s, t), (_k, want) in zip(got, paras):
        want = want.split(" ", 1)[1] if _k == "item" else want                               # (Word numbers it)
        same = difflib.SequenceMatcher(None, t.replace(" ", ""), want.replace(" ", "")).ratio()
        assert same > 0.95, (t, want)                     # (every line there – none lost by the page reading)


# ------------------------------------------------------------------ the scan window remembers; searchable afterwards
def _wait(app, cond, timeout=20.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


@pytest.fixture
def qapp():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def test_the_scan_window_opens_with_the_last_scans_choices(qapp, tmp_path):
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    s = config.Settings()
    s.download_dir = str(tmp_path)
    page = PdfToolsPage(s)
    t = page.show_tool("scan")
    t.dpi.setCurrentIndex(t.dpi.findData(600))
    t.colour.setCurrentIndex(t.colour.findData("gray"))
    t.ocr.setChecked(True)
    t.blank_new.setChecked(True)
    t.fmt.setCurrentIndex(t.fmt.findData("tiff"))
    assert _wait(qapp, lambda: (s.scan_last or {}).get("fmt") == "tiff", 5)
    page.close()
    again = config.load()                                         # (as the next start of the app reads it)
    page2 = PdfToolsPage(again)
    t2 = page2.show_tool("scan")
    assert t2.dpi.currentData() == 600 and t2.colour.currentData() == "gray"
    assert t2.ocr.isChecked() and t2.blank_new.isChecked() and t2.fmt.currentData() == "tiff"
    assert "English" in t2.ocr.toolTip()
    page2.close()
    again.scan_last = {}                                          # (the next tests start from the defaults)
    config.save(again)


def test_a_pdf_saved_without_ocr_can_be_made_searchable_with_one_click(qapp, tmp_path, monkeypatch):
    import pymupdf

    from udp import config, ocr
    from udp.gui.pdf_page import PdfToolsPage
    if "eng" not in ocr.installed_languages():
        pytest.skip("English OCR data not installed here")
    pic = tmp_path / "page.png"
    _document_picture(pic)
    s = config.Settings()
    s.download_dir = str(tmp_path)
    page = PdfToolsPage(s)
    t = page.show_tool("scan")
    t.ocr.setChecked(False)
    t.add_pictures([str(pic)])
    assert _wait(qapp, lambda: len(t.pages) == 1, 30)
    out = tmp_path / "scan.pdf"
    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getSaveFileName", lambda *a, **k: (str(out), ""))
    t._save()
    assert _wait(qapp, lambda: "Saved" in t.result.msg.text() and t.searchable_b.isVisibleTo(t), 60)
    assert not pymupdf.open(str(out))[0].get_text().strip()
    t.searchable_b.click()
    assert _wait(qapp, lambda: "searchable now" in t.result.msg.text(), 180), t.result.msg.text()
    assert "Interim Injunction" in pymupdf.open(str(out))[0].get_text()
    assert not t.searchable_b.isVisibleTo(t)
    page.close()


# ------------------------------------------------------------------ scanner and Office without PowerShell
class _Prop:
    def __init__(self, value=None, sub=0, values=(), lo=0, hi=0, step=1):
        self.Value, self.SubType, self.SubTypeValues = value, sub, list(values)
        self.SubTypeMin, self.SubTypeMax, self.SubTypeStep = lo, hi, step


class _Props:
    def __init__(self, d):
        self.d = d

    def Item(self, pid):                                            # noqa: N802 – COM's names
        if pid not in self.d:
            raise OSError("no such property")
        return self.d[pid]


class _Img:
    FileExtension = "png"
    HorizontalResolution = 300

    def SaveFile(self, p):                                          # noqa: N802
        cv2.imwrite(p, np.full((40, 30, 3), 200, np.uint8))


class _Coll:
    def __init__(self, items):
        self.items = list(items)
        self.Count = len(self.items)

    def Item(self, i):                                              # noqa: N802
        return self.items[i - 1]


class _Item:
    def __init__(self, sheets):
        self.sheets = sheets
        self.Properties = _Props({"6147": _Prop(150, sub=2, values=[150, 300, 600, 1200]), "6148": _Prop(150),
                                  "6146": _Prop(1), "6149": _Prop(0), "6150": _Prop(0),
                                  "6151": _Prop(0, hi=2550), "6152": _Prop(0, hi=3508), "4104": _Prop(24)})

    def Transfer(self, fmt):                                        # noqa: N802
        if self.sheets <= 0:
            e = OSError("empty")
            e.hresult = -2145320957                                 # (0x80210003: the feeder is empty)
            raise e
        self.sheets -= 1
        return _Img()


class _Device:
    def __init__(self, sheets):
        self.Properties = _Props({"3088": _Prop(0), "3096": _Prop(0), "3074": _Prop(8500), "3075": _Prop(11690)})
        self.item = _Item(sheets)
        self.Items = _Coll([self.item])


class _Info:
    def __init__(self, dev_id, name, dev):
        self.DeviceID, self.Type, self.dev = dev_id, 1, dev
        self.Properties = _Props({"Name": _Prop(name)})

    def Connect(self):                                              # noqa: N802
        return self.dev


@pytest.fixture
def fake_com(monkeypatch):
    """comtypes as on Windows, with a scanner (3 sheets in its feeder) and Word; PowerShell may not start."""
    import subprocess
    import sys
    import types
    made = {"dev": _Device(3), "word": []}

    class _Dialog:
        def ShowSelectDevice(self, *a):                             # noqa: N802
            return made["dev"]

    class _Docs:
        def Open(self, src, *a):                                    # noqa: N802
            made["word"].append(("open", src, a))
            doc = types.SimpleNamespace()
            doc.ExportAsFixedFormat = lambda out, kind: (made["word"].append(("pdf", kind)),
                                                         open(out, "wb").write(b"%PDF-1.7 fake"))
            doc.Close = lambda *a: None
            return doc

    class _Word:
        Documents = _Docs()

        def Quit(self):                                             # noqa: N802
            made["word"].append(("quit",))

    def create(progid, dynamic=False):
        return {"WIA.DeviceManager": types.SimpleNamespace(DeviceInfos=_Coll([_Info("dev-1", "Canon LiDE 110",
                                                                                     made["dev"])])),
                "WIA.CommonDialog": _Dialog(), "Word.Application": _Word()}[progid]
    client = types.ModuleType("comtypes.client")
    client.CreateObject = create
    com = types.ModuleType("comtypes")
    com.client = client
    com.COINIT_APARTMENTTHREADED = 2
    com.CoInitializeEx = lambda *_a: None
    com.CoUninitialize = lambda: None
    monkeypatch.setitem(sys.modules, "comtypes", com)
    monkeypatch.setitem(sys.modules, "comtypes.client", client)

    def no_powershell(*a, **k):
        raise AssertionError(f"a program was started: {a}")
    monkeypatch.setattr(subprocess, "Popen", no_powershell)
    monkeypatch.setattr(subprocess, "run", no_powershell)
    return made


def test_the_scanner_is_spoken_to_directly_without_powershell(fake_com, tmp_path, monkeypatch):
    from udp import scanner
    monkeypatch.setattr(scanner, "available", lambda: True)
    monkeypatch.setattr(scanner, "REST_S", 0.0)
    assert scanner.scanners() == [("dev-1", "Canon LiDE 110")]
    info: dict = {}
    pages = scanner.scan(str(tmp_path / "feed"), "feeder", dpi=280, device="dev-1", area="a4", info=info)
    assert len(pages) == 3 and all(p.endswith(".png") for p in pages)              # (until the feeder is empty)
    assert info == {"asked": 280, "dpi": 300}
    props = fake_com["dev"].item.Properties.d
    assert props["6147"].Value == 300                                               # (the nearest it can do)
    assert props["6151"].Value == int(210 / 25.4 * 300) and fake_com["dev"].Properties.d["3088"].Value == 1
    fake_com["dev"].item.sheets = 0
    with pytest.raises(scanner.ScanError, match="feeder is empty"):
        scanner.scan(str(tmp_path / "none"), "feeder", device="dev-1")
    fake_com["dev"].item.sheets = 2
    two = scanner.scan(str(tmp_path / "glass"), "flatbed", passes=2, device="dev-1")
    assert len(two) == 1 and "_x2" in two[0]                                       # (two passes, averaged)


def test_office_files_become_pdfs_through_com_without_powershell(fake_com, tmp_path, monkeypatch):
    from udp import pdf_convert
    monkeypatch.setattr(pdf_convert, "office_has", lambda kind: True)
    src = tmp_path / "letter.docx"
    src.write_bytes(b"x")
    out = pdf_convert.office_to_pdf(str(src), str(tmp_path / "letter.pdf"))
    assert open(out, "rb").read().startswith(b"%PDF")
    assert fake_com["word"][0][0] == "open" and ("pdf", 17) in fake_com["word"] and fake_com["word"][-1] == ("quit",)


# ------------------------------------------------------------------ the editor: rulers and grid, on to the next page,
# groups, deleting text exactly
def test_rulers_grid_scrolling_on_and_groups_in_the_editor(qapp, tmp_path):
    import pymupdf as fitz
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    from udp import config

    from .test_phase34 import _open, pump
    from .test_phase68 import digital
    a = qapp
    path = digital(tmp_path / "d.pdf")
    d = fitz.open(path)
    d.new_page()
    d.new_page()
    d.saveIncr()
    page, ed = _open(a, config.Settings(), path)
    view = ed.view
    before = view.canvas.grab().toImage()
    view.set_guides(True)
    after = view.canvas.grab().toImage()
    assert view.canvas.guides and before != after                       # (rulers and the grid are drawn)
    view.set_guides(False)

    def wheel(dy):
        vp = view.area.viewport()
        e = QWheelEvent(QPointF(50, 50), QPointF(vp.mapToGlobal(QPoint(50, 50))), QPoint(0, 0), QPoint(0, dy),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        a.sendEvent(vp, e)
        pump(a, 0.05)
    sb = view.area.verticalScrollBar()
    pump(a, 0.3)                                                        # (the page laid out)
    sb.setValue(sb.maximum())
    wheel(-120)
    assert view.pno == 0                                                # (one notch past the end: not yet)
    sb.setValue(sb.maximum())
    wheel(-120)
    assert view.pno == 1 and sb.value() == sb.minimum()                 # (two: on to the next page, at its top)
    sb.setValue(sb.minimum())
    wheel(120)
    sb.setValue(sb.minimum())
    wheel(120)
    assert view.pno == 0
    # groups: the logo and the picture stay together
    ed._clicked(150, 150)
    ed.view.canvas.mods = Qt.ShiftModifier
    ed._clicked(450, 350)
    ed.view.canvas.mods = Qt.NoModifier
    assert len(ed.multi) == 2
    ed._group()
    ed._select(None, apply=False)
    ed._clicked(450, 350)                                               # one of them clicked: both selected
    assert len(ed.multi) == 2 and ed._in_group()
    ed._move_many(0, 100)
    ed._select(None, apply=False)
    ed._clicked(450, 450)                                               # (where the picture is now)
    assert len(ed.multi) == 2
    ed._ungroup()
    ed._select(None, apply=False)
    ed._clicked(450, 450)
    assert not ed.multi and ed.sel is not None
    page.close()


def test_a_text_sharing_its_line_is_deleted_letter_by_letter(tmp_path):
    import pymupdf as fitz

    from udp import pdf_edit as pe
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((50, 100), "Plaintiff:", fontsize=12, fontname="hebo")
    page.insert_text((50, 104.5), "sons of the deceased", fontsize=9, fontname="helv")   # (tucked under it)
    page.insert_text((115, 100), "Ram Kumar", fontsize=12, fontname="helv")
    top = next(b for b in pe.text_blocks(doc, 0) if b.text.startswith("Plaintiff"))
    pe.replace_text(doc, top, "")
    left = " ".join(doc[0].get_text().split())
    assert left == "sons of the deceased"                               # (before: removed with it, unnoticed)
