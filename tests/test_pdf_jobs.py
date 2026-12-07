"""The helper process that runs heavy PDF work (so the window never freezes)."""
import threading
import time

import pymupdf as fitz
import pytest

from udp import pdf_jobs, pdf_tools as pt


def pdf(path, n=3):
    d = fitz.open()
    for i in range(n):
        d.new_page().insert_text((72, 72), f"Page {i + 1} tanmoy@example.com")
    d.save(str(path))
    return str(path)


def test_jobs_run_in_a_helper_process(tmp_path, settings):
    src = pdf(tmp_path / "a.pdf")
    before, after = pdf_jobs.run("compress", path=src, out=str(tmp_path / "c.pdf"), level="lossless")
    assert before > 0 and after > 0
    got = []
    out = pdf_jobs.run("merge", progress=got.append, items=[src, src], out=str(tmp_path / "m.pdf"))
    assert fitz.open(out).page_count == 6 and got and got[-1] == 1.0
    doc = pt.open_pdf(src)
    marks = pt.find_marks(doc, patterns=["Email addresses"])
    red = pdf_jobs.run("redact", path=src, out=str(tmp_path / "r.pdf"), marks=marks, remove_hidden=True)
    assert "tanmoy@" not in fitz.open(red)[0].get_text()
    res = pdf_jobs.run("compare", old_path=src, new_path=red)
    assert isinstance(res, pt.Comparison) and res.counts()["deleted"] >= 1
    rep = pdf_jobs.run("compare_report", res=res, out=str(tmp_path / "rep.pdf"))
    assert fitz.open(rep).page_count >= 2


def test_errors_come_back_as_messages(tmp_path, settings):
    with pytest.raises(pt.PdfError, match="Can't find missing.pdf"):
        pdf_jobs.run("compress", path=str(tmp_path / "missing.pdf"), out=str(tmp_path / "x.pdf"))


def test_stop_ends_the_helper_at_once(tmp_path, settings):
    import os
    if not os.path.exists("/usr/share/tesseract-ocr/5/tessdata/eng.traineddata"):
        pytest.skip("no OCR language file")
    d = fitz.open()
    for _ in range(12):                                   # 12 scanned pages: a long OCR job
        p = d.new_page()
        p.insert_image(p.rect, stream=fitz.open().new_page().get_pixmap(dpi=10).tobytes("png"))
        p.insert_text((72, 72), "x")
    scan = str(tmp_path / "scan.pdf")
    d.save(scan)
    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    t = time.time()
    with pytest.raises(InterruptedError):
        pdf_jobs.run("ocr_pdf", stop=stop, path=scan, out=str(tmp_path / "o.pdf"), languages=["eng"],
                     only_scans=False)
    assert time.time() - t < 6


def test_window_stays_responsive(tmp_path, settings):
    """The point of the helper: a long job doesn't block Python threads in the app."""
    src = pdf(tmp_path / "a.pdf", 40)
    done = threading.Event()

    def work():
        pdf_jobs.run("pdf_to_images", path=src, out_dir=str(tmp_path / "img"), fmt="png", dpi=200)
        done.set()
    threading.Thread(target=work).start()
    worst, last = 0.0, time.time()
    while not done.is_set():
        time.sleep(0.01)
        now = time.time()
        worst, last = max(worst, now - last), now
    assert worst < 0.25
