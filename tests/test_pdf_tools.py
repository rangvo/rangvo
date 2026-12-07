"""PDF Tools core: pages, merge, split, compress, protect, redact, compare (real PDFs made on the fly)."""
import os

import pymupdf as fitz
import pytest

from udp import pdf_tools as pt


def make_pdf(path, pages, toc=None, meta=True):
    doc = fitz.open()
    for text in pages:
        p = doc.new_page()
        p.insert_textbox(fitz.Rect(72, 72, 520, 760), text, fontsize=12)
    if toc:
        doc.set_toc(toc)
    if meta:
        doc.set_metadata({"author": "Tanmoy Secret", "title": "Private report"})
    doc.save(str(path))
    return str(path)


def page_texts(path, password=""):
    d = fitz.open(str(path))
    if password:
        d.authenticate(password)
    t = [p.get_text() for p in d]
    d.close()
    return t


def test_parse_ranges():
    assert pt.parse_ranges("1-3, 5, 8-", 10) == [0, 1, 2, 4, 7, 8, 9]
    assert pt.parse_ranges("", 3) == [0, 1, 2]
    assert pt.parse_ranges("3-1", 5) == [2, 1, 0]
    assert pt.parse_ranges("odd", 5) == [0, 2, 4]
    with pytest.raises(pt.PdfError):
        pt.parse_ranges("12", 5)
    with pytest.raises(pt.PdfError):
        pt.parse_ranges("abc", 5)


def test_page_organisation(tmp_path):
    src = make_pdf(tmp_path / "a.pdf", [f"Page {i}" for i in range(1, 6)])
    other = make_pdf(tmp_path / "b.pdf", ["Extra A", "Extra B"])
    doc = pt.open_pdf(src)
    pt.rotate_pages(doc, [0, 1], 90)
    assert doc[0].rotation == 90 and doc[2].rotation == 0
    pt.delete_pages(doc, [4])
    pt.reorder(doc, [3, 0, 1, 2])
    pt.insert_blank(doc, 1)
    assert pt.insert_file(doc, other, 2) == 2
    out = pt.save(doc, str(tmp_path / "org.pdf"))
    texts = [t.strip() for t in page_texts(out)]
    assert texts == ["Page 4", "", "Extra A", "Extra B", "Page 1", "Page 2", "Page 3"]
    with pytest.raises(pt.PdfError):
        pt.delete_pages(doc, list(range(doc.page_count)))
    ex = pt.extract_pages(src, [4, 0], str(tmp_path / "ex.pdf"))
    assert [t.strip() for t in page_texts(ex)] == ["Page 5", "Page 1"]


def test_merge_mixed_formats_with_bookmarks(tmp_path):
    from PIL import Image
    a = make_pdf(tmp_path / "Chapter one.pdf", ["A1", "A2", "A3"], toc=[[1, "Intro", 1], [1, "Body", 2]])
    img = tmp_path / "photo.png"
    Image.new("RGB", (800, 600), (200, 50, 50)).save(img)
    txt = tmp_path / "notes.txt"
    txt.write_text("Plain text notes for the merge.")
    out = pt.merge([(a, "2-3"), str(img), str(txt)], str(tmp_path / "merged.pdf"))
    d = fitz.open(out)
    assert d.page_count == 4
    assert "A2" in d[0].get_text() and "notes" in d[3].get_text()
    assert d[2].get_images()                                        # the photo page
    toc = d.get_toc()
    assert [t[1] for t in toc if t[0] == 1] == ["Chapter one", "photo", "notes"]
    assert [2, "Body", 1] in [t[:3] for t in toc]                   # kept the file's own bookmark
    d.close()


def test_split_modes(tmp_path):
    src = make_pdf(tmp_path / "big.pdf", [f"P{i}" for i in range(1, 8)],
                   toc=[[1, "Part A", 1], [1, "Part B", 4], [1, "Part C", 6]])
    outs = pt.split(src, str(tmp_path / "r"), "ranges", "1-2, 3-5, 6-")
    assert [len(page_texts(o)) for o in outs] == [2, 3, 2] and outs[0].endswith("big (1-2).pdf")
    assert [len(page_texts(o)) for o in pt.split(src, str(tmp_path / "e"), "every", "3")] == [3, 3, 1]
    assert len(pt.split(src, str(tmp_path / "s"), "single")) == 7
    bm = pt.split(src, str(tmp_path / "b"), "bookmarks")
    assert [os.path.basename(o) for o in bm] == ["big (Part A).pdf", "big (Part B).pdf", "big (Part C).pdf"]
    assert [len(page_texts(o)) for o in bm] == [3, 2, 2]
    sz = pt.split(src, str(tmp_path / "z"), "size", "0.0001")
    assert len(sz) == 7


def test_compress_shrinks_photos(tmp_path):
    from PIL import Image
    import numpy as np
    arr = (np.random.default_rng(1).random((1800, 2400, 3)) * 60 +
           np.linspace(0, 190, 2400)[None, :, None]).astype("uint8")
    Image.fromarray(arr).save(tmp_path / "photo.jpg", quality=95)
    doc = fitz.open()
    p = doc.new_page()
    p.insert_image(fitz.Rect(36, 36, 400, 280), filename=str(tmp_path / "photo.jpg"))
    p.insert_text((72, 400), "Caption stays as text", fontsize=12)
    src = str(tmp_path / "scan.pdf")
    doc.save(src)
    before, after = pt.compress(src, str(tmp_path / "small.pdf"), "strong")
    assert after < before * 0.25
    assert "Caption stays" in page_texts(tmp_path / "small.pdf")[0]
    b2, a2 = pt.compress(src, str(tmp_path / "ll.pdf"), "lossless")
    assert a2 <= b2


def test_password_protection_and_permissions(tmp_path):
    src = make_pdf(tmp_path / "salary.pdf", ["Confidential salary sheet"])
    out = pt.protect(src, str(tmp_path / "locked.pdf"), open_password="open123", owner_password="owner456",
                     allow_print=True, allow_copy=False, allow_edit=False)
    d = fitz.open(out)
    assert d.needs_pass and not d.authenticate("wrong")
    assert d.authenticate("open123")
    assert d.permissions & fitz.PDF_PERM_PRINT and not d.permissions & fitz.PDF_PERM_COPY
    assert "AES" in d.metadata.get("encryption", "") and "256" in d.metadata.get("encryption", "")
    d.close()
    with pytest.raises(pt.PdfError, match="password-protected"):
        pt.open_pdf(out)
    with pytest.raises(pt.PdfError, match="owner"):                     # restrictions are never bypassed
        pt.unprotect(out, str(tmp_path / "u1.pdf"), "open123")
    free = pt.unprotect(out, str(tmp_path / "u2.pdf"), "owner456")
    assert not fitz.open(free).is_encrypted and "salary" in page_texts(free)[0]
    only_perm = pt.protect(src, str(tmp_path / "noprint.pdf"), allow_print=False)
    info = pt.permissions(only_perm)
    assert info["encrypted"] and not info["needs_password"] and not info["print"]
    with pytest.raises(pt.PdfError):
        pt.protect(src, str(tmp_path / "x.pdf"), allow_print=True, allow_copy=True, allow_edit=True)


def test_redaction_removes_text_and_hidden_data(tmp_path):
    src = make_pdf(tmp_path / "kyc.pdf", [
        "Name: Tanmoy Khatua\nEmail: tanmoy.k@example.com\nPAN: ABCDE1234F\nAadhaar: 2345 6789 0123\n"
        "Phone: +91 98765 43210\nProject: Falcon launch plan"])
    d = fitz.open(src)
    d[0].add_text_annot((300, 300), "internal comment")
    d.embfile_add("secret.txt", b"attached secret")
    d.saveIncr()
    d.close()
    doc = pt.open_pdf(src)
    marks = pt.find_marks(doc, terms=["Falcon"], patterns=["Email addresses", "PAN numbers", "Aadhaar numbers",
                                                            "Phone numbers"])
    found = {m.text for m in marks}
    assert {"Falcon", "tanmoy.k@example.com", "ABCDE1234F", "2345 6789 0123"} <= found
    assert any("98765" in t for t in found)
    doc.close()
    out = pt.redact(src, str(tmp_path / "safe.pdf"), marks, remove_hidden=True)
    text = page_texts(out)[0]
    for secret in ("Falcon", "tanmoy.k@example.com", "ABCDE1234F", "2345 6789 0123", "98765"):
        assert secret not in text                                        # really gone, not just covered
    assert "Name: Tanmoy Khatua" in text                                  # the rest stays
    d = fitz.open(out)
    assert not d.metadata.get("author") and not d.metadata.get("title")
    assert d.embfile_count() == 0 and not list(d[0].annots())
    d.close()


def test_redact_area_removes_picture_pixels(tmp_path):
    from PIL import Image
    Image.new("RGB", (400, 200), (255, 0, 0)).save(tmp_path / "red.png")
    doc = fitz.open()
    p = doc.new_page()
    p.insert_image(fitz.Rect(100, 100, 500, 300), filename=str(tmp_path / "red.png"))
    src = str(tmp_path / "img.pdf")
    doc.save(src)
    out = pt.redact(src, str(tmp_path / "img_red.pdf"), [pt.Mark(0, (100, 100, 300, 300))], remove_hidden=False)
    d = fitz.open(out)
    xref = d[0].get_images()[0][0]
    pix = fitz.Pixmap(d, xref)
    left, right = pix.pixel(10, 100), pix.pixel(390, 100)
    assert left[:3] != (255, 0, 0) and right[:3] == (255, 0, 0)          # the covered half is erased


def test_compare_versions_and_report(tmp_path):
    old = make_pdf(tmp_path / "v1.pdf", ["The rent is 10000 rupees per month.\nPayment is due on the 5th.",
                                         "Clause 7: the tenant keeps a dog."])
    new = make_pdf(tmp_path / "v2.pdf", ["The rent is 12000 rupees per month.\nPayment is due on the 5th.\n"
                                         "A deposit of two months is required.",
                                         "Clause 7:"])
    res = pt.compare(old, new)
    c = res.counts()
    assert c["changed"] >= 1 and c["added"] >= 1 and c["deleted"] >= 1
    kinds = {(ch.kind, ch.old_text, ch.new_text) for ch in res.changes}
    assert ("changed", "10000", "12000") in kinds
    assert any(k == "added" and "deposit" in n for k, _o, n in kinds)
    assert any(k == "deleted" and "dog" in o for k, o, _n in kinds)
    assert 0 in res.visual_pages and 1 in res.visual_pages
    assert "added" in res.summary()
    rep = pt.compare_report(res, str(tmp_path / "report.pdf"))
    d = fitz.open(rep)
    assert d.page_count >= 3 and "Comparison report" in d[0].get_text() and "12000" in d[0].get_text()
    assert len(list(d[1].annots())) >= 2                               # highlights on the side-by-side page
    same = pt.compare(old, old)
    assert same.summary() == "No differences found."


# ---------------------------------------------------------------- review findings (regression tests)
def test_redaction_catches_forms_bookmarks_links_metadata_and_wrapped_phrases(tmp_path):
    doc = fitz.open()
    p = doc.new_page()
    p.insert_textbox(fitz.Rect(72, 72, 200, 200), "Signed by John\nSmith on behalf of the firm", fontsize=12)
    w = fitz.Widget()
    w.field_type, w.field_name, w.rect, w.field_value = fitz.PDF_WIDGET_TYPE_TEXT, "name", fitz.Rect(72, 300, 300, 320), "John Smith"
    p.add_widget(w)
    p.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(72, 400, 200, 415), "uri": "mailto:john.smith@corp.com"})
    p.insert_text((72, 412), "Write to us", fontsize=11)
    doc.set_toc([[1, "About John Smith", 1]])
    doc.set_metadata({"title": "Contract with John Smith"})
    src = str(tmp_path / "c.pdf")
    doc.save(src)
    d = pt.open_pdf(src)
    marks = pt.find_marks(d, terms=["John Smith", "john.smith@corp.com"], match_case=True)
    assert len([m for m in marks if m.page == 0]) >= 2                   # the wrapped "John / Smith" too
    d.close()
    out = pt.redact(src, str(tmp_path / "r.pdf"), marks, remove_hidden=False,
                    terms=["John Smith", "john.smith@corp.com"])
    r = fitz.open(out)
    everything = r[0].get_text() + str(r.get_toc()) + str(r.metadata) + str(r[0].get_links())
    for xref in range(1, r.xref_length()):
        try:
            everything += r.xref_object(xref) + (r.xref_stream(xref) or b"").decode("latin-1")
        except Exception:  # noqa: BLE001
            pass
    assert "Smith" not in everything and "john.smith" not in everything
    assert "on behalf of the firm" in " ".join(r[0].get_text().split())


def test_protection_is_kept_and_restrictions_respected(tmp_path):
    src = str(tmp_path / "s.pdf")
    doc = fitz.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"Secret page {i + 1}")
    doc.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o",
             permissions=fitz.PDF_PERM_PRINT | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE)
    pt.compress(src, str(tmp_path / "c.pdf"), "balanced", password="u")
    c = fitz.open(str(tmp_path / "c.pdf"))
    assert c.needs_pass and c.authenticate("u") and not c.permissions & fitz.PDF_PERM_COPY
    parts = pt.split(src, str(tmp_path / "parts"), "single", password="u")
    assert all(fitz.open(p).needs_pass for p in parts)                   # the pieces stay locked too
    locked = str(tmp_path / "locked.pdf")                                 # opens freely, no changes allowed
    fitz.open(src, filetype="pdf")
    d = fitz.open()
    d.new_page().insert_text((72, 72), "Read only")
    d.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="", owner_pw="boss",
           permissions=fitz.PDF_PERM_PRINT)
    with pytest.raises(pt.PdfError, match="owner"):
        pt.compress(locked, str(tmp_path / "x.pdf"))
    with pytest.raises(pt.PdfError, match="owner"):
        pt.split(locked, str(tmp_path / "y"), "single")
    pt.compress(locked, str(tmp_path / "ok.pdf"), password="boss")        # the owner may
    assert pt.permissions(str(tmp_path / "ok.pdf"))["encrypted"]


def test_split_never_overwrites(tmp_path):
    src = make_pdf(tmp_path / "b.pdf", ["A", "B"], toc=[[1, "Same", 1], [1, "Same", 2]])
    outs = pt.split(src, str(tmp_path / "o"), "bookmarks")
    assert len(set(outs)) == 2 and all(os.path.exists(o) for o in outs)
    again = pt.split(src, str(tmp_path / "o"), "bookmarks")
    assert not set(again) & set(outs)


def test_owner_login_keeps_protection_on_new_files(tmp_path):
    """Second review: after an owner login PyMuPDF reports 'everything allowed'; copies must keep the
    author's real permissions and still need a password."""
    src = str(tmp_path / "both.pdf")
    d = fitz.open()
    for i in range(2):
        d.new_page().insert_text((72, 72), f"P{i}")
    d.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o", permissions=fitz.PDF_PERM_PRINT)
    parts = pt.split(src, str(tmp_path / "parts"), "single", password="o")
    for p in parts:
        x = fitz.open(p)
        assert x.needs_pass and x.authenticate("o")
        y = fitz.open(p)
        assert y.authenticate("o") and pt.permissions(p, "o")["encrypted"]
    z = fitz.open(parts[0])
    z.authenticate("o")
    z2 = fitz.open(parts[0])
    assert z2.needs_pass


def test_redaction_keeps_other_comments_out_of_the_page_and_other_fields_fillable(tmp_path):
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((72, 72), "Candidate: Priya Sharma", fontsize=12)
    p.add_text_annot((400, 400), "Reviewer: candidate is weak")
    for name, y in (("name", 300), ("city", 340)):
        w = fitz.Widget()
        w.field_type, w.field_name, w.rect, w.field_value = fitz.PDF_WIDGET_TYPE_TEXT, name, fitz.Rect(72, y, 300, y + 20), \
            "Priya Sharma" if name == "name" else "Kolkata"
        p.add_widget(w)
    src = str(tmp_path / "f.pdf")
    doc.save(src)
    d = pt.open_pdf(src)
    marks = pt.find_marks(d, terms=["Priya Sharma"])
    d.close()
    out = pt.redact(src, str(tmp_path / "o.pdf"), marks, remove_hidden=True, terms=["Priya Sharma"])
    r = fitz.open(out)
    text = r[0].get_text()
    assert "weak" not in text and "Priya" not in text                      # comment deleted, not burned in
    fields = {w.field_name: w.field_value for w in r[0].widgets()}
    assert fields == {"city": "Kolkata"}                                   # the other field still works


def test_wrapped_phrase_found_in_a_two_column_page(tmp_path):
    doc = fitz.open()
    p = doc.new_page()
    p.insert_textbox(fitz.Rect(50, 72, 250, 300), "The tenant is John\nSmith who lives here.", fontsize=11)
    p.insert_textbox(fitz.Rect(320, 72, 540, 300), "Second column talks\nabout other things.", fontsize=11)
    src = str(tmp_path / "cols.pdf")
    doc.save(src)
    d = pt.open_pdf(src)
    marks = pt.find_marks(d, terms=["John Smith"], match_case=True)
    assert len(marks) == 2
