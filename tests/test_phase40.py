"""Phase 40 – Find Files upgrades: Indian-language search, Unpaywall, Wayback rescue, duplicate merging,
quality ranking, source-health notes, search-by-identifier, citation export, opt-in history, and the Windows
Defender scan of finished program downloads. Nothing here touches the real network: sources are stood in for,
and Net.fetch / _check_one are replaced, exactly like the earlier finder tests."""
import json
import types

import pytest

from udp import finder as fd
from udp import safescan, translit
from udp.postprocess import ChecksumError

SCREENSHOT = [("Deep Learning", "Goodfellow"), ("A short note", "")]


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


# ----------------------------------------------------------------- transliteration (Bengali / Hindi help)
def test_romanize_and_variants_match_the_document_example():
    assert translit.query_variants("গীতা") == ["গীতা", "गीता", "gita"]
    assert translit.query_variants("गीता") == ["गीता", "গীতা", "gita"]
    assert translit.romanize("মহাভারত") == "mahabharata"
    assert translit.romanize("রবীন্দ্রনাথ") == "rabindranatha"
    assert translit.query_variants("Python programming") == ["Python programming"]      # Latin: left alone
    assert translit.query_variants("১২৩") == ["১২৩", "१२३", "123"]


def test_search_runs_each_script_variant(monkeypatch, settings):
    seen = []

    def src(net, q, kind, exts, limit):
        seen.append(q)
        return [fd.Found(title="Gita", url=f"https://e.org/{q}.pdf", name="g.pdf", ext=".pdf", source="X")]
    monkeypatch.setitem(fd.SOURCES, "openalex", ("OpenAlex", src, ""))
    settings.finder_translit = True
    fd.search("গীতা", "any", ["openalex"], settings)
    assert seen == ["গীতা", "गीता", "gita"]                 # the Bengali word searched in all three forms
    seen.clear()
    settings.finder_translit = False
    fd.search("গীতা", "any", ["openalex"], settings)
    assert seen == ["গীতা"]                                 # off: searched only as typed


# ----------------------------------------------------------------- identifiers
def test_detect_identifier():
    assert fd.detect_identifier("10.1038/nphys1170") == ("doi", "10.1038/nphys1170")
    assert fd.detect_identifier("https://doi.org/10.1000/xyz123") == ("doi", "10.1000/xyz123")
    assert fd.detect_identifier("978-0-306-40615-7") == ("isbn", "9780306406157")
    assert fd.detect_identifier("ISBN 9780306406157") == ("isbn", "9780306406157")
    assert fd.detect_identifier("a94a8fe5ccb19ba61c4c0873d391e987982fbbd3")[0] == "sha1"
    assert fd.detect_identifier("quantum mechanics textbook") is None
    assert fd.detect_identifier("The 1984 book") is None                 # a year is not an identifier
    assert fd._isbn_norm("978-0-306-40615-8") == ""                      # wrong check digit: rejected


def test_a_pasted_doi_pulls_in_unpaywall_and_openalex(monkeypatch, settings):
    settings.finder_contact = "me@example.org"
    pay = {"doi": "10.1000/x", "title": "Great Paper", "year": 2020, "z_authors": [{"given": "A", "family": "B"}],
           "doi_url": "https://doi.org/10.1000/x",
           "best_oa_location": {"url_for_pdf": "https://repo.org/x.pdf", "license": "cc-by",
                                "url_for_landing_page": "https://repo.org/x"}}

    def fetch(self, url, params=None, limit=fd.MAX_BYTES):
        if "api.unpaywall.org" in url:
            return json.dumps(pay).encode(), "application/json", url
        return b'{"results": []}', "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fetch)
    res = fd.search("10.1000/x", "papers", [], settings)                    # nothing ticked – the DOI pulls them in
    assert any(f.source == "Unpaywall" and f.url == "https://repo.org/x.pdf" for f in res.files)
    assert res.files[0].doi == "10.1000/x"


def test_unpaywall_asks_for_a_contact(monkeypatch, settings):
    settings.finder_contact = ""
    monkeypatch.setattr(fd.Net, "fetch", lambda self, url, params=None, limit=fd.MAX_BYTES:
                        (b'{"results": []}', "application/json", url))
    res = fd.search("10.1000/x", "papers", ["unpaywall"], settings)
    assert "Unpaywall" in res.needs and "contact" in res.needs["Unpaywall"]


def test_a_file_hash_cannot_be_searched(monkeypatch, settings):
    monkeypatch.setattr(fd.Net, "fetch", lambda self, url, params=None, limit=fd.MAX_BYTES:
                        (b'{"results": []}', "application/json", url))
    res = fd.search("a94a8fe5ccb19ba61c4c0873d391e987982fbbd3", "any", ["openalex"], settings)
    assert "Search by hash" in res.problems


# ----------------------------------------------------------------- Wayback rescue for dead links
def test_wayback_rescue_when_every_address_is_dead(monkeypatch, settings):
    snap = "https://web.archive.org/web/2020id_/https://gone.org/paper.pdf"

    def check_one(url, ext, s=None):
        if "web.archive.org" in url:
            return "ok", "", 1000, url
        return "mismatch", "doesn't have this file any more (404)", None, url
    monkeypatch.setattr(fd, "_check_one", check_one)
    monkeypatch.setattr(fd.Net, "fetch", lambda self, url, params=None, limit=fd.MAX_BYTES: (
        json.dumps({"archived_snapshots": {"closest": {"available": True,
                    "url": "http://web.archive.org/web/2020/https://gone.org/paper.pdf"}}}).encode(),
        "application/json", url))
    f = fd.Found(title="x", url="https://gone.org/paper.pdf", name="p.pdf", ext=".pdf", source="X")
    verdict, msg, size, final = fd.check(f, settings)
    assert verdict == "ok" and "Wayback" in msg and "web.archive.org" in final


def test_no_wayback_copy_keeps_the_original_verdict(monkeypatch, settings):
    monkeypatch.setattr(fd, "_check_one", lambda url, ext, s=None: ("mismatch", "404", None, url))
    monkeypatch.setattr(fd.Net, "fetch", lambda self, url, params=None, limit=fd.MAX_BYTES:
                        (json.dumps({"archived_snapshots": {}}).encode(), "application/json", url))
    f = fd.Found(title="x", url="https://gone.org/p.pdf", name="p.pdf", ext=".pdf", source="X")
    assert fd.check(f, settings)[0] == "mismatch"


# ----------------------------------------------------------------- cleaning, duplicates, ranking, health
def test_clean_url_drops_only_tracking():
    assert fd._clean_url("https://x.org/f.pdf?utm_source=a&token=keep&fbclid=zz") == "https://x.org/f.pdf?token=keep"
    assert fd._clean_url("https://x.org/f.pdf") == "https://x.org/f.pdf"


def test_same_file_from_two_sources_is_merged_by_doi(monkeypatch, settings):
    def a(net, q, kind, exts, limit):
        return [fd.Found(title="Paper", url="https://a.org/p.pdf?utm_source=x", name="p.pdf", ext=".pdf",
                         source="A", doi="10.1/same")]

    def b(net, q, kind, exts, limit):
        return [fd.Found(title="Paper", url="https://b.org/p.pdf", name="p.pdf", ext=".pdf", source="B",
                         doi="10.1/same")]
    monkeypatch.setitem(fd.SOURCES, "openalex", ("A", a, ""))
    monkeypatch.setitem(fd.SOURCES, "arxiv", ("B", b, ""))
    res = fd.search("paper", "papers", ["openalex", "arxiv"], settings)
    same = [f for f in res.files if f.doi == "10.1/same"]
    assert len(same) == 1                                              # merged into one
    urls = {same[0].url, *same[0].alt}                                 # (which source wins is thread-order)
    assert urls == {"https://a.org/p.pdf", "https://b.org/p.pdf"}      # the other address kept as a fallback
    assert all("utm_source" not in u for u in urls)                    # tracking stripped


def test_ranking_prefers_newer_and_clearer_licence(monkeypatch, settings):
    def src(net, q, kind, exts, limit):
        return [
            fd.Found(title="paper", url="https://e.org/old.pdf", name="o.pdf", ext=".pdf", source="X",
                     year="1990", licence="all rights reserved"),
            fd.Found(title="paper", url="https://e.org/new.pdf", name="n.pdf", ext=".pdf", source="X",
                     year="2021", licence="Public Domain"),
        ]
    monkeypatch.setitem(fd.SOURCES, "openalex", ("X", src, ""))
    res = fd.search("paper", "papers", ["openalex"], settings)
    assert res.files[0].year == "2021"                                # newer, clearer licence first


def test_a_broken_source_is_called_out(monkeypatch, settings):
    def src(net, q, kind, exts, limit):
        return [fd.Found(title="", url="https://e.org/1.pdf", name="1.pdf", ext=".pdf", source="X")]
    monkeypatch.setitem(fd.SOURCES, "openalex", ("OpenAlex", src, ""))
    res = fd.search("anything", "papers", ["openalex"], settings)
    assert "format may have changed" in res.problems.get("OpenAlex", "")


# ----------------------------------------------------------------- citations
def test_citation_bibtex_and_apa():
    f = fd.Found(title="Deep Learning", url="https://e.org/d.pdf", name="d.pdf", ext=".pdf", source="OpenAlex",
                 author="Ian Goodfellow, Yoshua Bengio", year="2016", doi="10.5555/deep")
    bib = fd.citation(f, "bibtex")
    assert bib.startswith("@article{goodfellow2016,") and "Ian Goodfellow and Yoshua Bengio" in bib
    assert "doi = {10.5555/deep}" in bib and "title = {Deep Learning}" in bib
    apa = fd.citation(f, "apa")
    assert apa.startswith("Ian Goodfellow, & Yoshua Bengio (2016). Deep Learning.") and "doi.org/10.5555/deep" in apa
    book = fd.Found(title="A Novel", url="https://e.org/n.epub", name="n.epub", ext=".epub", source="Gutenberg",
                    author="Jane Roe", year="1899", isbn="9780306406157")
    assert fd.citation(book, "bibtex").startswith("@book{roe1899,") and "isbn = {9780306406157}" in fd.citation(book, "bibtex")


# ----------------------------------------------------------------- Windows Defender scan
def test_defender_scan_reads_the_result(monkeypatch, tmp_path):
    p = tmp_path / "setup.exe"
    p.write_bytes(b"MZ....")
    monkeypatch.setattr(safescan, "tool_path", lambda: r"C:\MpCmdRun.exe")
    monkeypatch.setattr(safescan, "_run", lambda cmd, timeout: (0, "Scan finished. Found no threats."))
    assert safescan.scan_file(str(p)) == ("clean", "")
    monkeypatch.setattr(safescan, "_run", lambda cmd, timeout: (2, "Threat  : Trojan:Win32/Test\nfound"))
    status, detail = safescan.scan_file(str(p))
    assert status == "threat" and "Trojan:Win32/Test" in detail
    monkeypatch.setattr(safescan, "tool_path", lambda: "")
    assert safescan.scan_file(str(p))[0] == "unavailable"


def test_scan_postprocessor_blocks_a_threat_and_notes_a_clean_one(monkeypatch, tmp_path):
    p = tmp_path / "tool.exe"
    p.write_bytes(b"MZ")
    s = types.SimpleNamespace(finder_scan_programs=True)
    item = types.SimpleNamespace(note="")
    monkeypatch.setattr(safescan, "available", lambda: True)
    monkeypatch.setattr(safescan, "scan_file", lambda path, timeout=0: ("threat", "Virus:X"))
    with pytest.raises(ChecksumError):
        safescan.scan_postprocessor(item, str(p), s)
    monkeypatch.setattr(safescan, "scan_file", lambda path, timeout=0: ("clean", ""))
    safescan.scan_postprocessor(item, str(p), s)
    assert "Windows Defender" in item.note


def test_scan_postprocessor_skips_documents_and_when_off(monkeypatch, tmp_path):
    doc = tmp_path / "book.pdf"
    doc.write_bytes(b"%PDF-1.4")
    called = []
    monkeypatch.setattr(safescan, "available", lambda: (called.append(1), True)[1])
    item = types.SimpleNamespace(note="")
    safescan.scan_postprocessor(item, str(doc), types.SimpleNamespace(finder_scan_programs=True))   # a PDF: not a program
    exe = tmp_path / "x.exe"
    exe.write_bytes(b"MZ")
    safescan.scan_postprocessor(item, str(exe), types.SimpleNamespace(finder_scan_programs=False))  # turned off
    assert not called and item.note == ""


# ----------------------------------------------------------------- opt-in search history (GUI)
def test_history_is_kept_only_when_turned_on(app, settings, monkeypatch):
    from udp.gui.finder_page import FinderPage
    from udp.db import Database
    import tempfile
    import os
    db = Database(os.path.join(tempfile.mkdtemp(), "udp.db"))
    from udp.manager import DownloadManager
    page = FinderPage(DownloadManager(settings, db, autostart_loop=False), settings)
    monkeypatch.setattr("udp.gui.finder_page.run_in_thread", lambda work, done, failed: None)   # don't search for real
    settings.finder_history_on = False
    page._last, page._stop = 0, None
    page.query.setText("secret search")
    page.search()
    assert settings.finder_history == []                                 # off: nothing kept
    settings.finder_history_on = True
    page._last, page._stop = 0, None
    page.search()
    assert "secret search" in settings.finder_history                    # on: remembered


# ----------------------------------------------------------------- registry
def test_unpaywall_is_a_known_source_and_ticked_by_default():
    from udp.config import Settings
    assert "unpaywall" in fd.SOURCES
    assert "unpaywall" in Settings().finder_sources
