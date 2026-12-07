"""Phase 65: PDF extras – booklets (printing and a booklet PDF), page numbers and watermarks, fillable forms (fill in,
make, find the blanks, fill many from a spreadsheet), digital signatures (own certificate, .pfx, USB token; checking
them) and Batch – one job on a whole folder."""
import csv
import os
import shutil
import subprocess
import threading

import pymupdf as fitz
import pytest

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


def _pdf(path, pages=4, text="Page", rotate=None):
    d = fitz.open()
    for i in range(pages):
        d.new_page().insert_text((72, 100), f"{text} {i + 1}", fontsize=24)
    for pno, r in (rotate or {}).items():
        d[pno].set_rotation(r)
    d.save(str(path))
    return str(path)


def _ink(page, rect) -> int:
    """How many dark-ish pixels a part of a page has (something was drawn there)."""
    pix = page.get_pixmap(dpi=50, clip=rect, colorspace=fitz.csGRAY)
    return sum(1 for b in pix.samples if b < 200)


@pytest.fixture
def certs(tmp_path, monkeypatch):
    """Certificates in a folder of this test's own."""
    from udp import pdf_sign as ps
    d = tmp_path / "certs"
    (d / "trusted").mkdir(parents=True)
    monkeypatch.setattr(ps, "certs_dir", lambda: str(d))
    return d


# ================================================================== booklets, numbers, watermarks
def test_booklet_order_and_booklet_pdf(tmp_path):
    from udp import pdf_tools as pt
    sides = pt.booklet_sides(list(range(10)))                       # 10 pages → 12 → 3 sheets, 6 sides
    assert sides == [[None, 0], [1, None], [9, 2], [3, 8], [7, 4], [5, 6]]
    flat = [p for s in sides for p in s if p is not None]
    assert sorted(flat) == list(range(10))
    two = pt.booklet_sides(list(range(16)), sheets_per_booklet=2)   # two booklets of 8 pages
    assert two[0] == [7, 0] and two[4] == [15, 8]
    src = _pdf(tmp_path / "book.pdf", 6)
    out, sheets = pt.make_booklet(src, str(tmp_path / "b.pdf"))
    assert sheets == 2
    b = fitz.open(out)
    assert b.page_count == 4 and b[0].rect.width == pytest.approx(2 * 595, abs=1)
    first = b[0].get_text()
    assert "Page 1" in first and "Page 6" not in first                 # (8 slots: front of sheet 1 = blank | 1)
    assert b[1].get_text().split() == ["Page", "2"]
    a4, _n = pt.make_booklet(src, str(tmp_path / "a4.pdf"), paper="a4", pages="1-4")
    r = fitz.open(a4)[0].rect
    assert r.width > r.height and abs(r.width - 842) < 1               # A4 turned


def test_page_numbers_and_watermark_on_turned_pages(tmp_path):
    from udp import pdf_tools as pt
    src = _pdf(tmp_path / "s.pdf", 4, rotate={1: 90, 2: 180, 3: 270})
    out, n = pt.add_page_numbers(src, str(tmp_path / "n.pdf"), "bottom-center", "Page {n} of {total}", start=1)
    d = fitz.open(out)
    assert n == 4 and all(f"Page {i + 1} of 4" in d[i].get_text() for i in range(4))
    for i in range(4):                                               # at the bottom as the page is seen
        vis = d[i].rect
        words = [w for w in d[i].get_text("words") if w[4] == "of"]
        y = (fitz.Rect(words[0][:4]) * d[i].rotation_matrix).y1
        assert y > vis.height * 0.85, (i, y, vis)
    out2, _ = pt.add_page_numbers(src, str(tmp_path / "n2.pdf"), "outside", "পৃষ্ঠা {n}", skip_first=True)
    d2 = fitz.open(out2)
    assert _ink(d2[1], fitz.Rect(0, d2[1].rect.height * 0.85, d2[1].rect.width / 2, d2[1].rect.height)) > 0
    wm, k = pt.add_watermark(src, str(tmp_path / "w.pdf"), "গোপনীয় DRAFT", opacity=0.5)
    w = fitz.open(wm)
    assert k == 4 and all("DRAFT" in w[i].get_text() for i in range(4))
    plain = fitz.open(src)
    for i in range(4):                                               # the middle of each page got the stamp
        c = w[i].rect
        mid = fitz.Rect(c.width * 0.3, c.height * 0.3, c.width * 0.7, c.height * 0.7)
        assert _ink(w[i], mid) > _ink(plain[i], mid) + 20
    with pytest.raises(pt.PdfError):
        pt.add_watermark(src, str(tmp_path / "x.pdf"), "  ")
    rot, m = pt.rotate_file(src, str(tmp_path / "r.pdf"), 90, pages="1")
    assert m == 1 and fitz.open(rot)[0].rotation == 90


# ================================================================== printing a booklet
def test_printing_a_booklet(app, tmp_path):  # noqa: F811
    from PySide6.QtPrintSupport import QPrinter
    from PySide6.QtGui import QPageLayout
    from udp.gui import printing as pr
    plan = pr.sheet_plan(list(range(5)), "booklet")
    assert plan == [[None, 0], [1, None], [None, 2], [3, 4]]
    assert pr.sheet_plan(list(range(5)), "booklet", "front") == [[None, 0], [None, 2]]
    assert pr.sheet_plan(list(range(5)), "booklet", "back") == [[1, None], [3, 4]]
    assert pr.sheet_plan(list(range(5)), "booklet", "both", reverse=True) == [[None, 2], [3, 4], [None, 0],
                                                                              [1, None]]
    assert pr.sheet_plan(list(range(5)), 2) == [[0, 1], [2, 3], [4]]
    doc = fitz.open(_pdf(tmp_path / "s.pdf", 5))
    out = str(tmp_path / "printed.pdf")
    p = QPrinter(QPrinter.HighResolution)
    p.setOutputFormat(QPrinter.PdfFormat)
    p.setOutputFileName(out)
    pr.booklet_printer(p, "both")
    assert p.pageLayout().orientation() == QPageLayout.Landscape     # (two-sided: asked for – a PDF "printer" has
    #                                                                  no duplex, a real one takes DuplexShortSide)
    assert pr.render(p, doc, list(range(5)), dpi=40, per_sheet="booklet") == 5
    got = fitz.open(out)
    assert got.page_count == 4 and got[0].rect.width > got[0].rect.height    # 4 sides, landscape
    left, right = fitz.Rect(0, 0, got[1].rect.width / 2, got[1].rect.height), \
        fitz.Rect(got[1].rect.width / 2, 0, got[1].rect.width, got[1].rect.height)
    assert _ink(got[1], left) > 0 and _ink(got[1], right) == 0                 # back of sheet 1: page 2 | blank
    # the preview's bar
    state = {}
    pv = pr.make_preview(None, QPrinter(QPrinter.HighResolution), "t", state, lambda _p: None, 5, 0)
    pv.per_sheet_box.setCurrentIndex(pv.per_sheet_box.findData("booklet"))
    assert state["per_sheet"] == "booklet" and not pv.sides_box.isHidden()
    assert "booklet of 2 sheets" in pv.info_label.text() and "fold" in pv.info_label.text()
    pv.sides_box.setCurrentIndex(pv.sides_box.findData("front"))
    assert state["side"] == "front" and "turn the stack" in pv.info_label.text()
    pv.per_sheet_box.setCurrentIndex(pv.per_sheet_box.findData(1))
    assert pv.sides_box.isHidden()
    pv.close()


# ================================================================== forms
def _paper_form(path):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 100), "Name: ______________________", fontsize=12)
    p.insert_text((72, 130), "Date of birth ...................................", fontsize=12)
    p.insert_htmlbox((72, 145, 400, 170), "<p style='font-size:12px'>☐ I agree to the terms</p>")
    p.draw_line((150, 200), (400, 200))
    p.insert_text((72, 200), "Address", fontsize=12)
    p.draw_rect((72, 220, 84, 232))
    p.insert_text((90, 230), "Send me news", fontsize=12)
    p.insert_text((72, 280), "Signature: ____________________", fontsize=12)
    d.save(str(path))
    return str(path)


def test_find_the_blanks_and_make_a_form(tmp_path):
    from udp import pdf_forms as pf
    from udp import pdf_tools as pt
    doc = fitz.open(_paper_form(tmp_path / "paper.pdf"))
    found = pf.find_blanks(doc)
    kinds = {f.name: f.kind for f in found}
    assert kinds == {"Name": "text", "Date of birth": "text", "I agree to the terms": "check", "Address": "text",
                     "Send me news": "check", "Signature": "signature"}, kinds
    name_box = next(f for f in found if f.name == "Name")
    assert name_box.rect[0] > 100                                   # starts after "Name:"
    pf.add_found(doc, found)
    assert pf.find_blanks(doc) == []                                # (already have boxes)
    pf.add_field(doc, 0, (72, 300, 300, 320), "radio", "Membership", ["Yearly", "Life member"], required=True)
    pf.add_field(doc, 0, (72, 330, 300, 350), "combo", "City", ["Kolkata", "Delhi"])
    pf.add_field(doc, 0, (72, 360, 300, 400), "multiline", "Notes")
    assert pf.add_field(doc, 0, (72, 410, 300, 430), "text", "Name") == "Name 2"     # names stay unique
    with pytest.raises(pt.PdfError):
        pf.add_field(doc, 0, (72, 440, 300, 460), "combo", "Empty")             # no choices
    form = str(tmp_path / "form.pdf")
    pt.save(doc, form)
    again = fitz.open(form)                                          # read back from the file
    fields = {f.name: f for f in pf.fields(again)}
    assert fields["Membership"].kind == "radio" and fields["Membership"].choices == ["Yearly", "Life_member"]
    assert fields["Membership"].required and len(fields["Membership"].boxes) == 2
    assert fields["City"].choices == ["Kolkata", "Delhi"] and fields["Notes"].kind == "multiline"
    cat = again.pdf_catalog()                                         # default fonts (else a tick shows as "3")
    assert again.xref_get_key(cat, "AcroForm/DR/Font/ZaDb")[0] == "xref"
    assert pf.missing_required(again) == ["Membership"]
    assert pf.remove_field(again, "Name 2") == 1


def test_fill_a_form_flatten_and_scripts(tmp_path):
    from udp import pdf_forms as pf
    from udp import pdf_tools as pt
    doc = fitz.open(_paper_form(tmp_path / "paper.pdf"))
    pf.add_found(doc, pf.find_blanks(doc))
    pf.add_field(doc, 0, (72, 300, 300, 320), "radio", "Membership", ["Yearly", "Life member"])
    form = str(tmp_path / "form.pdf")
    pt.save(doc, form)
    out, n = pf.fill(form, str(tmp_path / "filled.pdf"),
                     {"Name": "তন্ময় খাটুয়া", "Date of birth": "01/02/1995", "Send me news": "yes",
                      "I agree to the terms": True, "Membership": "Life member", "Nobody": "x"})
    assert n == 5
    f = {x.name: x.value for x in pf.fields(fitz.open(out))}
    assert f["Name"] == "তন্ময় খাটুয়া" and f["Date of birth"] == "01/02/1995"
    assert f["Send me news"] is True and f["Membership"] == "Life_member"
    page = fitz.open(out)[0]
    name_rect = next(w.rect for w in page.widgets() if w.field_name == "Name")
    assert _ink(page, name_rect) > 15                                  # Bengali is drawn (not empty boxes)
    flat, _n = pf.fill(form, str(tmp_path / "flat.pdf"), {"Date of birth": "01/02/1995"}, flatten=True)
    fl = fitz.open(flat)
    assert not list(fl[0].widgets()) and "01/02/1995" in fl[0].get_text()
    # a protected form stays protected
    prot = str(tmp_path / "prot.pdf")
    pt.protect(form, prot, open_password="pw1", allow_forms=True)
    with pytest.raises(pt.PdfError):
        pf.fill(prot, str(tmp_path / "x.pdf"), {"Name": "A"})
    o, _ = pf.fill(prot, str(tmp_path / "p2.pdf"), {"Name": "A"}, password="pw1")
    assert fitz.open(o).needs_pass


def test_fill_many_from_csv_and_excel(tmp_path):
    from openpyxl import Workbook
    from udp import pdf_forms as pf
    from udp import pdf_tools as pt
    doc = fitz.open(_paper_form(tmp_path / "paper.pdf"))
    pf.add_found(doc, pf.find_blanks(doc))
    form = str(tmp_path / "Membership form.pdf")
    pt.save(doc, form)
    table = tmp_path / "people.csv"
    with open(table, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["NAME", "date_of_birth", "Send me news", "unused"])
        w.writerow(["Asha Roy", "02/03/1990", "yes", "z"])
        w.writerow(["Rahul Sen", "04/05/1985", "", "z"])
        w.writerow(["", "", "", ""])                                  # (empty rows are left out)
    assert pf.match_columns(["Name", "Date of birth", "Send me news", "Address"], ["NAME", "date_of_birth",
                                                                               "Send me news"]) == {
        "Name": "NAME", "Date of birth": "date_of_birth", "Send me news": "Send me news"}
    res = pf.fill_from_table(form, str(table), str(tmp_path / "out"), name_column="NAME")
    assert res["rows"] == 2 and [os.path.basename(p) for p in res["files"]] == [
        "Membership form – Asha Roy.pdf", "Membership form – Rahul Sen.pdf"]
    vals = {x.name: x.value for x in pf.fields(fitz.open(res["files"][1]))}
    assert vals["Name"] == "Rahul Sen" and vals["Send me news"] is False
    wb = Workbook()
    ws = wb.active
    ws.append(["Name", "Address"])
    ws.append(["Mita", "Kolkata"])
    ws.append([42, None])
    wb.save(tmp_path / "t.xlsx")
    res2 = pf.fill_from_table(form, str(tmp_path / "t.xlsx"), str(tmp_path / "out2"))
    assert len(res2["files"]) == 2 and {x.name: x.value for x in pf.fields(fitz.open(res2["files"][1]))}["Name"] == "42"
    (tmp_path / "bad.csv").write_text("Colour,Size\nred,1\n", encoding="utf-8")
    with pytest.raises(pt.PdfError, match="No column"):
        pf.fill_from_table(form, str(tmp_path / "bad.csv"), str(tmp_path / "out3"))


def test_forms_tool_makes_and_fills(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QDialog, QMessageBox
    from udp import pdf_forms as pf
    from udp.config import Settings
    from udp.gui import pdf_extras as px
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(Settings())
    t = page.show_tool("forms")
    src = _paper_form(tmp_path / "paper.pdf")
    t.open_path(src)
    assert t.none_l.isVisible() or not t.editors
    t.make_b.setChecked(True)
    t._find_blanks()
    assert t.dirty and t.flist.count() == 6
    t.kind_buttons["combo"].setChecked(True)
    assert t.view.canvas.mode == "draw"
    monkeypatch.setattr(px.FieldDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(px.FieldDialog, "values", lambda self: ("City", ["Kolkata", "Delhi"], True))
    t._drawn(fitz.Rect(72, 300, 300, 320))
    assert t.flist.count() == 7 and "City" in t.flist.currentItem().text()
    t.flist.setCurrentRow(t.flist.count() - 1)
    t._remove()
    assert t.flist.count() == 6
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a) or QMessageBox.Cancel)
    t.open_path(_pdf(tmp_path / "other.pdf"))                        # not saved yet: asks, Cancel keeps it
    assert asked and t.path == src
    t._save_form()
    assert not t.dirty and t.path.endswith("paper_form.pdf") and os.path.exists(t.path)
    t.fill_b.setChecked(True)
    assert set(t.editors) >= {"Name", "Address", "Send me news"}
    t.editors["Name"].setText("Asha")
    t._apply("Name")
    t.editors["Send me news"].setChecked(True)
    assert t.values()["Name"] == "Asha" and t.values()["Send me news"] is True
    t._save_filled()
    assert wait(app, lambda: t.result.paths, 60)
    vals = {x.name: x.value for x in pf.fields(fitz.open(t.result.paths[0]))}
    assert vals["Name"] == "Asha" and vals["Send me news"] is True
    page.close()


# ================================================================== digital signatures
def test_sign_and_check(tmp_path, certs):
    from udp import pdf_sign as ps
    from udp import pdf_tools as pt
    pfx = ps.make_certificate("তন্ময় Khatua", "secret1", email="t@example.com", org="Home")
    assert os.path.exists(pfx) and os.path.exists(pfx[:-4] + ".cer")
    mine = ps.my_certificates()
    assert mine[0].name == "তন্ময় Khatua" and mine[0].self_signed and mine[0].email == "t@example.com"
    with pytest.raises(pt.PdfError):
        ps.make_certificate("X", "123")                                # too short a password
    me = {"kind": "pfx", "path": pfx, "password": "secret1"}
    src = _pdf(tmp_path / "contract.pdf", 2)
    r = ps.sign(src, str(tmp_path / "s1.pdf"), me, page=1, rect=(300, 700, 520, 770), reason="I agree",
                location="Kolkata")
    assert r["signer"] == "তন্ময় Khatua" and not r["protection_removed"]
    checks = ps.verify(r["out"])
    assert len(checks) == 1 and checks[0].verdict == "ok" and checks[0].reason == "I agree"
    assert checks[0].intact and checks[0].whole and "Signed by" in checks[0].summary()
    assert _ink(fitz.open(r["out"])[1], fitz.Rect(300, 700, 520, 770)) > 50            # the visible stamp
    assert ps.signed_count(r["out"]) == 1 and ps.signed_count(src) == 0
    # a second signature keeps the first one valid
    r2 = ps.sign(r["out"], str(tmp_path / "s2.pdf"), me, visible=False)
    c2 = ps.verify(r2["out"])
    assert [c.verdict for c in c2] == ["ok", "ok"] and c2[0].changes == "forms"
    # changed afterwards: the signature says so
    d = fitz.open(r["out"])
    d[0].insert_text((72, 300), "added later")
    d.save(str(tmp_path / "changed.pdf"))
    assert ps.verify(str(tmp_path / "changed.pdf"))[0].verdict == "bad"
    shutil.copy(r["out"], tmp_path / "incr.pdf")
    d = fitz.open(str(tmp_path / "incr.pdf"))
    d[0].insert_text((72, 300), "added later")
    d.saveIncr()
    d.close()
    assert ps.verify(str(tmp_path / "incr.pdf"))[0].verdict == "changed"
    with pytest.raises(pt.PdfError, match="Wrong password"):
        ps.sign(src, str(tmp_path / "x.pdf"), dict(me, password="nope"))
    with pytest.raises(pt.PdfError, match="new name"):
        ps.sign(src, src, me)


def test_locking_signature_places_and_protected_pdfs(tmp_path, certs):
    from udp import pdf_forms as pf
    from udp import pdf_sign as ps
    from udp import pdf_tools as pt
    pfx = ps.make_certificate("Signer", "secret1")
    me = {"kind": "pfx", "path": pfx, "password": "secret1"}
    src = _pdf(tmp_path / "doc.pdf", 1)
    locked = ps.sign(src, str(tmp_path / "locked.pdf"), me, visible=False, lock="forms")["out"]
    assert ps.is_locked(locked)
    with pytest.raises(pt.PdfError, match="locked"):
        ps.sign(locked, str(tmp_path / "x.pdf"), me, rect=(72, 72, 272, 132))
    ok = ps.sign(locked, str(tmp_path / "l2.pdf"), me, visible=False)["out"]
    assert [c.verdict for c in ps.verify(ok)] == ["ok", "ok"]
    with pytest.raises(pt.PdfError, match="first signature"):
        ps.sign(ok, str(tmp_path / "x2.pdf"), me, visible=False, lock="all")
    # a form's own places to sign
    d = fitz.open()
    d.new_page()
    pf.add_field(d, 0, (72, 600, 272, 660), "signature", "Applicant")
    pf.add_field(d, 0, (300, 600, 500, 660), "signature", "Officer")
    form = str(tmp_path / "form.pdf")
    pt.save(d, form)
    assert [n for n, _p, _r in ps.empty_signature_fields(form)] == ["Applicant", "Officer"]
    s1 = ps.sign(form, str(tmp_path / "f1.pdf"), me, field_name="Applicant")["out"]
    assert [n for n, _p, _r in ps.empty_signature_fields(s1)] == ["Officer"]
    s2 = ps.sign(s1, str(tmp_path / "f2.pdf"), me, field_name="Officer")["out"]
    assert [c.verdict for c in ps.verify(s2)] == ["ok", "ok"]
    # password-protected: signed as an unprotected copy (said so); restricted files need the owner password
    prot = str(tmp_path / "prot.pdf")
    pt.protect(src, prot, open_password="u1", allow_edit=False)
    with pytest.raises(pt.PdfError):
        ps.sign(prot, str(tmp_path / "p1.pdf"), me, rect=(72, 72, 272, 132), password="u1")
    prot2 = str(tmp_path / "prot2.pdf")
    pt.protect(src, prot2, open_password="u1", allow_edit=True, allow_copy=True)
    r = ps.sign(prot2, str(tmp_path / "p2.pdf"), me, rect=(72, 72, 272, 132), password="u1")
    assert r["protection_removed"] and ps.verify(r["out"])[0].verdict == "ok"


def test_trust_someone_elses_certificate(tmp_path, certs, monkeypatch):
    from udp import pdf_sign as ps
    theirs = tmp_path / "theirs"
    pfx = ps.make_certificate("Other Person", "secret1", folder=str(theirs))
    out = ps.sign(_pdf(tmp_path / "d.pdf", 1), str(tmp_path / "s.pdf"),
                  {"kind": "pfx", "path": pfx, "password": "secret1"}, visible=False)["out"]
    c = ps.verify(out)[0]
    assert c.verdict == "unknown" and c.self_signed and "self-made" in c.summary()
    info = ps.trust_certificate(pfx[:-4] + ".cer")
    assert info.name == "Other Person" and os.path.exists(info.path)
    assert ps.verify(out)[0].verdict == "ok"
    (tmp_path / "junk.cer").write_bytes(b"nope")
    with pytest.raises(Exception):
        ps.trust_certificate(str(tmp_path / "junk.cer"))
    added = ps.add_certificate(pfx, "secret1")
    assert os.path.dirname(added) == str(certs) and ps.my_certificates()[0].name == "Other Person"


SOFTHSM = next((p for p in ("/usr/lib/softhsm/libsofthsm2.so", "/usr/lib/x86_64-linux-gnu/softhsm/libsofthsm2.so")
                if os.path.exists(p)), "")


@pytest.mark.skipif(not (SOFTHSM and shutil.which("softhsm2-util") and shutil.which("pkcs11-tool")),
                    reason="needs SoftHSM2 and OpenSC (a software USB token)")
def test_sign_with_a_usb_token(tmp_path, certs, monkeypatch):
    pytest.importorskip("pkcs11")
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    from udp import pdf_sign as ps
    from udp import pdf_tools as pt
    (tmp_path / "tokens").mkdir()
    conf = tmp_path / "softhsm2.conf"
    conf.write_text(f"directories.tokendir = {tmp_path / 'tokens'}\n")
    monkeypatch.setenv("SOFTHSM2_CONF", str(conf))
    subprocess.run(["softhsm2-util", "--init-token", "--free", "--label", "ePass", "--pin", "1234", "--so-pin",
                    "5678"], check=True, capture_output=True)
    pfx = ps.make_certificate("DSC Holder", "secret1", folder=str(tmp_path / "c"))
    key, cert, _ = ps.open_pfx(pfx, "secret1")
    (tmp_path / "k.der").write_bytes(key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption()))
    (tmp_path / "c.der").write_bytes(cert.public_bytes(Encoding.DER))
    for typ, f in (("privkey", "k.der"), ("cert", "c.der")):
        subprocess.run(["pkcs11-tool", "--module", SOFTHSM, "--login", "--pin", "1234", "--write-object",
                        str(tmp_path / f), "--type", typ, "--id", "01", "--label", "sign"], check=True,
                       capture_output=True)
    found = ps.token_certificates(SOFTHSM)
    assert [(t.token, t.cert_id, t.info.name) for t in found] == [("ePass", "01", "DSC Holder")]
    spec = {"kind": "pkcs11", "lib": SOFTHSM, "token": "ePass", "cert_id": "01", "pin": "1234"}
    r = ps.sign(_pdf(tmp_path / "d.pdf", 1), str(tmp_path / "s.pdf"), spec, rect=(72, 72, 272, 132))
    assert r["signer"] == "DSC Holder" and ps.verify(r["out"])[0].intact
    with pytest.raises(pt.PdfError, match="Wrong PIN"):
        ps.sign(_pdf(tmp_path / "d2.pdf", 1), str(tmp_path / "s2.pdf"), dict(spec, pin="0000"))


def test_sign_tool(app, tmp_path, certs, monkeypatch):  # noqa: F811
    from udp import pdf_sign as ps
    from udp.config import Settings
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr("udp.gui.pdf_extras.save_settings", lambda s: None)
    pfx = ps.make_certificate("Tanmoy", "secret1")
    s = Settings()
    s.sign_with = pfx
    page = PdfToolsPage(s)
    t = page.show_tool("sign")
    t.open_path(_pdf(tmp_path / "doc.pdf", 2))
    assert t.view.pno == 1 and t.sigs.item(0).text() == "Not signed yet."
    assert t.picker.box.currentData() == pfx and t.where_draw.isChecked()
    t._sign()
    assert "Drag a box" in t.result.msg.text()
    t._drawn(fitz.Rect(300, 700, 520, 770))
    assert t.view.canvas.selected is not None
    t.picker.secret.setText("secret1")
    t.reason.setText("Approved")
    t._sign()
    assert t.picker.secret.text() == ""                               # never kept
    assert wait(app, lambda: t.result.paths, 60), t.result.msg.text()
    signed = t.result.paths[0]
    assert signed.endswith("doc_signed.pdf") and s.sign_reason == "Approved"
    t.open_path(signed)
    assert wait(app, lambda: t.sigs.count() and t.sigs.item(0).text() != "Checking…", 60)
    assert t.sigs.item(0).text().startswith("✓ Signed by Tanmoy")
    page.close()


# ================================================================== batch
def _folder(tmp_path):
    src = tmp_path / "Invoices"
    (src / "2025").mkdir(parents=True)
    _pdf(src / "INV-001.pdf", 3)
    _pdf(src / "2025" / "INV-103.pdf", 2)
    (src / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    (src / "notes.txt").write_text("hello")
    return src


def test_batch_plan(tmp_path):
    from udp import pdf_batch as pb
    src = _folder(tmp_path)
    out = pb.default_out_dir(str(src), "compress")
    assert out == str(tmp_path / "Invoices – Compressed")
    items = pb.plan([str(src)], "compress", out)
    assert [i.rel.replace("\\", "/") for i in items] == ["INV-001.pdf", "broken.pdf", "2025/INV-103.pdf"] or \
        sorted(i.rel.replace("\\", "/") for i in items) == ["2025/INV-103.pdf", "INV-001.pdf", "broken.pdf"]
    assert {os.path.relpath(i.out, out).replace("\\", "/") for i in items} == {"INV-001.pdf", "broken.pdf",
                                                                              "2025/INV-103.pdf"}
    assert len(pb.plan([str(src)], "compress", out, subfolders=False)) == 2
    assert [os.path.basename(i.src) for i in pb.plan([str(src)], "to_pdf", out)] == ["notes.txt"]
    # results inside the folder are never taken as files to do (the marker)
    inner = src / "Done"
    pb.mark_output(str(inner))
    _pdf(inner / "INV-001.pdf", 1)
    assert all("Done" not in i.rel for i in pb.plan([str(src)], "compress", out))
    # what is there already is skipped
    os.makedirs(out)
    _pdf(os.path.join(out, "INV-001.pdf"), 1)
    st = {i.rel: i.status for i in pb.plan([str(src)], "compress", out)}
    assert st["INV-001.pdf"] == "skipped" and st["broken.pdf"] == "waiting"
    # same name, two sources → (2)
    (src / "a.docx").write_text("x")
    (src / "a.png").write_bytes(b"x")
    outs = sorted(os.path.basename(i.out) for i in pb.plan([str(src)], "to_pdf", str(tmp_path / "p"),
                                                           subfolders=False))
    assert outs == ["a (2).pdf", "a.pdf", "notes.pdf"]
    assert pb.plan([str(src / "INV-001.pdf")], "numbers", str(src))[0].status == "skipped"   # would replace itself


def test_batch_jobs_one_by_one(tmp_path, certs):
    from udp import pdf_batch as pb
    from udp import pdf_jobs
    from udp import pdf_sign as ps
    from udp import pdf_tools as pt
    src = str(_pdf(tmp_path / "in.pdf", 3))
    out_root = str(tmp_path / "out")

    def one(action, opts=None, name="in.pdf", source=src):
        return pdf_jobs.run("batch_one", action=action, src=source, out=os.path.join(out_root, action, name),
                            options=dict(opts or {}, out_root=out_root))
    assert "Page 1 of 3" in fitz.open(one("numbers", {"fmt": "Page {n} of {total}"})["outputs"][0])[0].get_text()
    assert "COPY" in fitz.open(one("watermark", {"text": "COPY"})["outputs"][0])[0].get_text()
    assert fitz.open(one("rotate", {"angle": 180})["outputs"][0])[2].rotation == 180
    assert one("booklet")["note"] == "1 sheet"
    assert one("flatten")["note"].startswith("no form fields")
    assert "Page 2" in open(one("to_text", name="in.txt")["outputs"][0], encoding="utf-8").read()
    pics = one("to_images", {"dpi": 40}, name="in")
    assert pics["note"] == "3 pictures" and all(os.path.exists(p) for p in pics["outputs"])
    c = one("compress")
    assert c["after"] <= c["before"]
    locked = one("protect", {"open_password": "pw", "allow_copy": True, "allow_edit": True})["outputs"][0]
    assert fitz.open(locked).needs_pass
    assert not fitz.open(one("unprotect", {"password": "pw"}, source=locked)["outputs"][0]).needs_pass
    (tmp_path / "pic.png").write_bytes(fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 30), 0).tobytes("png"))
    assert fitz.open(one("to_pdf", name="pic.pdf", source=str(tmp_path / "pic.png"))["outputs"][0]).page_count == 1
    pfx = ps.make_certificate("Batch Signer", "secret1")
    signed = one("sign", {"signer": {"kind": "pfx", "path": pfx, "password": "secret1"}, "stamp": "last",
                          "reason": "Checked"})["outputs"][0]
    assert ps.verify(signed)[0].intact and ps.verify(signed)[0].reason == "Checked"
    with pytest.raises(pt.PdfError, match="digitally signed"):              # changing a signed file: not by default
        one("numbers", name="s.pdf", source=signed)
    assert one("numbers", {"allow_signed": True}, name="s2.pdf", source=signed)["outputs"]
    with pytest.raises(pt.PdfError):
        one("numbers", name="b.pdf", source=str(tmp_path / "nothing.pdf"))
    assert not [f for r, _d, fs in os.walk(out_root) for f in fs if ".part" in f]
    assert os.path.exists(os.path.join(out_root, pb.MARKER))
    # what a stopped batch leaves is cleaned up
    os.makedirs(os.path.join(out_root, "x.part"))
    open(os.path.join(out_root, "y.part.pdf"), "w").close()
    assert pb.leftovers(out_root) == 2


def test_batch_tool_runs_and_stops(app, tmp_path):  # noqa: F811
    from udp import pdf_batch as pb
    from udp.config import Settings
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(Settings())
    t = page.show_tool("batch")
    src = _folder(tmp_path)
    t.open_path(str(src))
    t.action.setCurrentIndex(t.action.findData("numbers"))
    assert t.out.path == str(tmp_path / "Invoices – Numbered") and not t.signed_too.isHidden()
    t._start()
    assert wait(app, lambda: t.go.isEnabled(), 90)
    st = {i.rel.replace("\\", "/"): i.status for i in t.items}
    assert st == {"INV-001.pdf": "done", "broken.pdf": "failed", "2025/INV-103.pdf": "done"}
    assert "2 done · 1 failed" in t.result.msg.text()
    assert t.table.rowCount() == 3 and "damaged" in t.table.item(
        [i.rel for i in t.items].index("broken.pdf"), 2).text()
    assert os.path.exists(tmp_path / "Invoices – Numbered" / "2025" / "INV-103.pdf")
    rep = pb.report_csv(t.items, str(tmp_path / "r.csv"))
    assert "broken.pdf" in open(rep, encoding="utf-8-sig").read()
    t._start()                                                        # again: what is done is skipped
    assert wait(app, lambda: t.go.isEnabled(), 90)
    assert [i.status for i in t.items].count("skipped") == 2
    # Stop: the rest is not started, nothing half-made is left
    for i in range(6):
        _pdf(src / f"more{i}.pdf", 30)
    t.action.setCurrentIndex(t.action.findData("watermark"))
    t._start()
    t._stop()
    assert wait(app, lambda: t.go.isEnabled(), 90)
    assert "stopped" in t.result.msg.text()
    assert not [f for r, _d, fs in os.walk(t.out.path) for f in fs if ".part" in f]
    # the protect job asks for the password twice
    t.action.setCurrentIndex(t.action.findData("protect"))
    c = t.pages["protect"].c
    c["open_password"].setText("a1")
    c["again"].setText("a2")
    t._start()
    assert "different" in t.result.msg.text()
    page.close()


def test_jobs_carry_signature_checks(tmp_path, certs):
    from udp import pdf_jobs
    from udp import pdf_sign as ps
    pfx = ps.make_certificate("Job", "secret1")
    out = ps.sign(_pdf(tmp_path / "d.pdf", 1), str(tmp_path / "s.pdf"),
                  {"kind": "pfx", "path": pfx, "password": "secret1"}, visible=False)["out"]
    res = pdf_jobs.run("verify", path=out)
    assert isinstance(res[0], ps.SigCheck) and res[0].signer == "Job" and res[0].intact
