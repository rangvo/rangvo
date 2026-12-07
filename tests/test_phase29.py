"""Phase 29: Find Files – keyword search over free, legal sources (udp/finder.py) and its safety checks.

The real services can't be reached from the test machine, so each one is answered with a recorded-style reply in
the shape its official API documents; the security checks run for real (and against a local server)."""
import json
import os
import socket
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import finder as fd  # noqa: E402
from tests.conftest import Handler  # noqa: E402

IA_SEARCH = {"response": {"numFound": 2, "docs": [
    {"identifier": "bhagavadgita00arno", "title": "The Bhagavad Gita", "creator": ["Arnold, Edwin"], "year": "1900",
     "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
    {"identifier": "../../etc", "title": "bad id"}]}}
IA_META = {"metadata": {"title": "The Bhagavad Gita"}, "files": [
    {"name": "__ia_thumb.jpg", "format": "Item Tile", "size": "32244"},
    {"name": "bhagavadgita00arno.pdf", "format": "Text PDF", "size": "5242880"},
    {"name": "bhagavadgita00arno.epub", "format": "EPUB", "size": "1711119"},
    {"name": "bhagavadgita00arno_meta.xml", "format": "Metadata"},
    {"name": "secret.pdf", "format": "Text PDF", "private": "true"},
    {"name": "setup.exe", "format": "Windows Executable", "size": "100"}]}
COMMONS = {"query": {"pages": [
    {"title": "File:Taj Mahal <b>sunrise</b>.jpg", "imageinfo": [{
        "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Taj.jpg", "size": 2048000, "mime": "image/jpeg",
        "descriptionurl": "https://commons.wikimedia.org/wiki/File:Taj.jpg",
        "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"},
                        "Artist": {"value": "<a href='//x'>Some&nbsp;One</a>"}}}]},
    {"title": "File:Evil.jpg", "imageinfo": [{"url": "http://192.168.1.1/admin.jpg", "size": 1}]}]}}
OPENVERSE = {"results": [{"title": "Rain on roof", "url": "https://cdn.freesound.org/rain.mp3", "filetype": "mp3",
                          "filesize": 300000, "license": "by", "license_version": "4.0", "creator": "A",
                          "foreign_landing_url": "https://freesound.org/s/1/", "provider": "freesound"}]}
OPENALEX = {"results": [
    {"id": "https://openalex.org/W1", "display_name": "Solar cell efficiency tables", "publication_year": 2024,
     "best_oa_location": {"pdf_url": "https://journal.example.org/paper.pdf", "landing_page_url":
                          "https://doi.org/10.1/x", "license": "cc-by", "source": {"display_name": "Prog. PV"}},
     "open_access": {"is_oa": True}, "authorships": [{"author": {"display_name": "M. Green"}}]},
    {"id": "https://openalex.org/W2", "display_name": "Closed", "best_oa_location": {},
     "open_access": {"oa_url": "https://x.example.org/landing"}}]}
ARXIV = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2401.00001v1</id>
<published>2024-01-01T00:00:00Z</published><title>Graphene  solar
cells</title><author><name>A. Author</name></author>
<link href="http://arxiv.org/abs/2401.00001v1" rel="alternate" type="text/html"/>
<link title="pdf" href="http://arxiv.org/pdf/2401.00001v1" rel="related" type="application/pdf"/></entry></feed>"""
GUTENDEX = {"results": [
    {"id": 7164, "title": "Gitanjali", "authors": [{"name": "Tagore, Rabindranath"}], "copyright": False,
     "formats": {"application/epub+zip": "https://www.gutenberg.org/ebooks/7164.epub3.images",
                 "text/plain; charset=us-ascii": "https://www.gutenberg.org/ebooks/7164.txt.utf-8"}},
    {"id": 1, "title": "Still in copyright", "copyright": True, "formats": {"application/epub+zip": "https://x/y.epub"}}]}


@pytest.fixture()
def canned(monkeypatch):
    """Answer the services' official addresses with the replies above (no real network)."""
    asked = []

    def get(self, url, params=None, limit=fd.MAX_BYTES):
        self._check(__import__("httpx").Request("GET", url))         # the same link checks as for real
        asked.append((url, params))
        if "archive.org/advancedsearch" in url:
            return json.dumps(IA_SEARCH).encode()
        if "archive.org/metadata/" in url:
            return json.dumps(IA_META).encode()
        if "commons.wikimedia.org" in url:
            return json.dumps(COMMONS).encode()
        if "api.openverse.org" in url:
            return json.dumps(OPENVERSE if "audio" in url else {"results": []}).encode()
        if "api.openalex.org" in url:
            return json.dumps(OPENALEX).encode()
        if "export.arxiv.org" in url:
            return ARXIV
        if "gutendex.com" in url:
            return json.dumps(GUTENDEX).encode()
        if "openlibrary.org/search.json" in url:
            return json.dumps({"docs": []}).encode()
        if "api.semanticscholar.org" in url or "library.oapen.org" in url:
            return json.dumps({"data": []} if "semantic" in url else []).encode()
        if "europepmc" in url:
            return json.dumps({"resultList": {"result": []}}).encode()
        if "searx.example.org" in url:
            return json.dumps({"results": [
                {"url": "https://files.example.net/report.pdf", "title": "Report", "engine": "duckduckgo"},
                {"url": "https://www.example.net/page.html", "title": "A page"},
                {"url": "http://10.0.0.5/inside.pdf", "title": "LAN"},
                {"url": "https://files.example.net/free.pdf.exe", "title": "Free PDF"}]}).encode()
        raise RuntimeError("unexpected address " + url)
    monkeypatch.setattr(fd.Net, "get", get)
    return asked


# ------------------------------------------------------------------ the search
def test_any_type_finds_files_from_every_source(canned, settings):
    settings.finder_contact = "me@example.org"          # (Phase 33: without one, Commons is searched via Openverse)
    res = fd.search("gita solar rain", "any", list(fd.SOURCES), settings)
    by = {}
    for f in res.files:
        by.setdefault(f.source, []).append(f)
    assert set(by) >= {"Internet Archive", "Wikimedia Commons", "Openverse", "OpenAlex", "arXiv", "Project Gutenberg"}
    ia = {f.name for f in by["Internet Archive"]}
    assert "bhagavadgita00arno.pdf" in ia and "bhagavadgita00arno.epub" in ia
    assert not any("secret" in n or "meta" in n or "thumb" in n for n in ia)       # private / housekeeping files
    ia_pdf = next(f for f in by["Internet Archive"] if f.ext == ".pdf")
    assert ia_pdf.url == "https://archive.org/download/bhagavadgita00arno/bhagavadgita00arno.pdf"
    assert ia_pdf.licence == "Public domain" and ia_pdf.size == 5242880 and ia_pdf.author == "Arnold, Edwin"
    exe = next(f for f in by["Internet Archive"] if f.ext == ".exe")
    assert exe.risky and res.files[-1].risky                    # programs: marked and listed last
    c = by["Wikimedia Commons"]
    assert len(c) == 1 and c[0].title == "Taj Mahal sunrise" and c[0].author == "Some One"   # no HTML, no LAN link
    assert by["arXiv"][0].url == "https://arxiv.org/pdf/2401.00001v1" and by["arXiv"][0].title == "Graphene solar cells"
    assert [f.title for f in by["Project Gutenberg"]] == ["Gitanjali"] and by["Project Gutenberg"][0].ext == ".epub"
    assert [f.title for f in by["OpenAlex"]] == ["Solar cell efficiency tables"]   # no PDF = not listed
    for k in ("openlibrary", "semanticscholar", "europepmc", "oapen", "zenodo", "standardebooks",   # (not canned here)
              "wikisource", "librivox", "nasa", "github", *fd.PERSONAL_KEYS):     # (Phases 93, 105)
        res.problems.pop(fd.SOURCES[k][0], None)
    assert not res.problems and "match(es)" in fd.describe(res)


def test_file_type_from_the_list_or_typed_in_the_words(canned, settings):
    settings.finder_contact = "me@example.org"
    res = fd.search("gita", "ebooks")
    assert res.files and all(f.ext in fd.KIND_EXTS["ebooks"] for f in res.files)
    q, kind, exts = fd.parse_query("bhagavad gita filetype:epub")
    assert q == "bhagavad gita" and exts == {".epub"} and kind == "ebooks"
    before = len(canned)
    res = fd.search("bhagavad gita filetype:epub", "any")
    assert res.files and {f.ext for f in res.files} == {".epub"}
    asked = [u for u, _p in canned[before:]]
    assert asked and not any("openalex" in u or "arxiv" in u for u in asked)        # (they only have PDFs)
    res = fd.search("rain", "audio", list(fd.SOURCES), settings)
    assert [f.source for f in res.files] == ["Openverse"]


def test_one_source_failing_doesnt_stop_the_others(canned, monkeypatch, settings):
    real = fd._commons

    def broken(*a):
        raise RuntimeError("answered 503")
    monkeypatch.setattr(fd, "SOURCES", {**fd.SOURCES, "commons": ("Wikimedia Commons", broken, "")})
    settings.finder_contact = "me@example.org"
    res = fd.search("gita", "any", ["archive", "commons", "gutenberg"], settings)
    assert res.problems == {"Wikimedia Commons": "answered 503"} and res.files
    assert real is not broken


def test_searxng_is_one_of_your_sources_and_its_results_are_checked(canned, settings):
    ok, why, src = fd.check_source({"name": "Searx", "kind": "searxng", "url": "http://searx.example.org"})
    assert not ok and "https" in why                                               # internet server: https only
    ok, _w, src = fd.check_source({"name": "Searx", "kind": "searxng", "url": "https://searx.example.org"})
    settings.finder_custom = [src]
    res = fd.search("annual report", "any", [f"my:{src['id']}"], settings)
    urls = [f.url for f in res.files]
    assert "https://files.example.net/report.pdf" in urls
    assert not any("10.0.0.5" in u or u.endswith(".html") for u in urls)            # LAN link, web page: dropped
    disguised = next(f for f in res.files if f.url.endswith(".pdf.exe"))
    assert disguised.risky and disguised.ext == ".exe"
    assert fd.check_source({"name": "Home", "kind": "searxng", "url": "http://192.168.1.20:8888", "lan": True})[0]
    assert not fd.check_source({"name": "Home", "kind": "searxng", "url": "http://192.168.1.20:8888"})[0]


def test_query_is_cleaned_and_short_queries_refused(canned):
    res = fd.search("a", "any")
    assert not res.files and res.problems
    assert fd.clean_query("solar\u202ecells\x00 <script>x</script>") == "solarcells x"
    fd.search("solar <b>cells</b>", "papers", ["arxiv"])
    params = canned[-1][1]
    assert params["search_query"] == "all:solar AND all:cells"


def test_stop_ends_a_search(monkeypatch):
    stop = threading.Event()

    def slow(net, *a):
        for _ in range(50):
            net._check(__import__("httpx").Request("GET", "https://archive.org/x"))
            time.sleep(0.05)
        return []
    monkeypatch.setattr(fd, "SOURCES", {"archive": ("Internet Archive", slow, "")})
    threading.Timer(0.2, stop.set).start()
    t = time.monotonic()
    res = fd.search("gita", "any", ["archive"], stop=stop)
    assert time.monotonic() - t < 2 and res.problems == {"Internet Archive": "stopped"}


# ------------------------------------------------------------------ safety of links and names
@pytest.mark.parametrize("url,ok", [
    ("https://archive.org/download/x/y.pdf", True), ("http://example.org/a.pdf", True),
    ("ftp://example.org/a.pdf", False), ("file:///C:/Windows/win.ini", False), ("javascript:alert(1)", False),
    ("https://user:pw@example.org/a.pdf", False), ("http://127.0.0.1/a.pdf", False), ("http://[::1]/a", False),
    ("http://192.168.0.1/cfg", False), ("http://10.1.2.3/", False), ("http://169.254.169.254/latest", False),
    ("http://[::ffff:192.168.0.1]/", False), ("http://localhost/a", False), ("http://router.lan/a", False),
    ("http://nas.local/a", False), ("http://printer/", False), ("https://exa mple.org/a", False),
    ("https://example.org/a\nb", False), ("http://0.0.0.0/", False), ("http://224.0.0.1/", False)])
def test_safe_link(url, ok):
    assert fd.safe_link(url)[0] is ok


def test_dns_pointing_inside_is_refused(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: [(2, 1, 6, "", ("192.168.1.1", 0))])
    assert not fd.resolves_public("evil.example.com")
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0)),
                                                                   (2, 1, 6, "", ("10.0.0.1", 0))])
    assert not fd.resolves_public("half.example.com")                 # one private address is enough to refuse
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))])
    assert fd.resolves_public("example.com")


def test_names_and_risky_types():
    assert fd.safe_name("../../Windows/System32/evil", ".pdf") == "Windows System32 evil.pdf"
    assert fd.is_risky("invoice.pdf.exe") and fd.is_risky("photo\u202egpj.exe") and fd.is_risky("macro.xlsm")
    assert not fd.is_risky("report.pdf") and not fd.is_risky("song.mp3")
    assert fd.ext_of("https://x.org/a/b.PDF?download=1") == ".pdf" and fd.ext_of("https://x.org/") == ""


@pytest.mark.parametrize("head,ext,ctype,verdict", [
    (b"%PDF-1.7\n", ".pdf", "application/pdf", "ok"),
    (b"<!DOCTYPE html><html>login", ".pdf", "text/html", "web page"),
    (b"MZ\x90\x00", ".pdf", "application/pdf", "disguised"),
    (b"PK\x03\x04", ".epub", "", "ok"), (b"\xff\xd8\xff\xe0", ".jpg", "", "ok"), (b"GIF89a", ".png", "", "mismatch"),
    (b"ID3\x03", ".mp3", "", "ok"), (b"\x00\x00\x00\x18ftypmp42", ".mp4", "", "ok"), (b"MZ", ".exe", "", "ok"),
    (b"hello", ".xyz", "", "unchecked")])
def test_sniffing_the_first_bytes(head, ext, ctype, verdict):
    assert fd.sniff(head, ext, ctype)[0] == verdict


def test_check_before_download(server, monkeypatch):
    # the local test server stands in for a public website (the checks for private addresses are switched off
    # for 127.0.0.1 only in this test – they are tested above)
    real_ok = fd._ip_ok
    monkeypatch.setattr(fd, "_ip_ok", lambda ip: ip.startswith("127.") or real_ok(ip))
    monkeypatch.setattr(fd, "_BAD_HOSTS", __import__("re").compile(r"^$"))
    Handler.static["/f/real.pdf"] = (b"%PDF-1.4\n" + b"x" * 5000, "application/pdf")
    Handler.static["/f/fake.pdf"] = (b"<!doctype html><html><body>Please log in</body></html>", "text/html")
    Handler.static["/f/trap.pdf"] = (b"MZ" + b"\x00" * 3000, "application/pdf")

    def found(path):
        return fd.Found(title="t", url=server + path, name=path.rsplit("/", 1)[1], ext=".pdf", source="test")
    v, msg, size, final = fd.check(found("/f/real.pdf"))
    assert v == "ok" and size == 5009 and final == server + "/f/real.pdf"
    assert fd.check(found("/f/fake.pdf"))[0] == "web page"
    assert fd.check(found("/f/trap.pdf"))[0] == "disguised"
    monkeypatch.setattr(fd, "_ip_ok", real_ok)
    assert fd.check(found("/f/real.pdf"))[0] == "refused"              # normally 127.0.0.1 is never fetched


# ------------------------------------------------------------------ the page
def test_find_files_page(app, settings, canned, tmp_path, monkeypatch):
    from udp.gui.finder_page import FinderPage

    class FakeManager:
        def __init__(self):
            self.added = []

        def add(self, url, **kw):
            self.added.append((url, kw))
    m = FakeManager()
    settings.finder_sources = ["archive", "gutenberg"]
    settings.finder_known = list(fd.SOURCES)            # (no new built-ins to switch on)
    settings.finder_auto = False                        # (no looking for new sources in this test)
    settings.finder_previews = False                    # (pictures of the results: tests/test_phase31.py)
    page = FinderPage(m, settings)
    page.query.setText("gita")
    page.search()
    end = time.time() + 20
    while time.time() < end and page._stop is not None:
        app.processEvents()
        time.sleep(0.02)
    assert page.table.rowCount() == len(page.files) >= 3, page.status.text()
    assert "Internet Archive" in fd.problems_text(page.res)          # (Phase 31: behind the Details button)
    risky_row = next(r for r, f in enumerate(page.files) if f.risky)
    assert page.table.item(risky_row, 1).text().startswith("⚠")
    page._tick_all(True)
    assert page.table.item(risky_row, 0).checkState() == __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.Unchecked
    verdicts = {".pdf": ("ok", "", 10, ""), ".epub": ("web page", "the link opens a web page", None, "")}
    monkeypatch.setattr(fd, "check", lambda f, s=None: verdicts.get(f.ext, ("ok", "", None, "")))
    page.download()
    end = time.time() + 10
    while time.time() < end and "Added" not in page.status.text():
        app.processEvents()
        time.sleep(0.02)
    assert m.added and all(kw["filename"] for _u, kw in m.added)
    assert not any(u.endswith(".exe") or ".epub" in u for u, _kw in m.added)   # risky: not ticked; web page: refused
    assert "Not downloaded" in page.status.text()
    assert page.note.textFormat() == __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.PlainText


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a
