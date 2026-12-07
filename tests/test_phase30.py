"""Phase 30: Find Files – relevance, help when nothing is free, your own sources, sources found automatically
(signed list, public SearXNG servers) and the OWASP review fixes (address pinning, odd IP spellings, TLS,
XML, sizes). The real services can't be reached from the test machine: their answers are given in the shape of
their official APIs."""
import base64
import json
import os
import socket
import ssl
import time

import httpcore
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import finder as fd  # noqa: E402
from tests.conftest import Handler  # noqa: E402

SABISTON = "Sabiston Textbook of Surgery (22nd Ed. International Edition)"
OPENALEX_OFF_TOPIC = {"results": [
    {"display_name": "Case presentation on a rare cause of small bowel obstruction", "publication_year": 2021,
     "best_oa_location": {"pdf_url": "https://www.ijsurgery.com/a.pdf"}, "authorships": []},
    {"display_name": "Güncel Cerrahi Tedavi", "publication_year": 2023,
     "best_oa_location": {"pdf_url": "https://books.akademisyen.net/b.pdf"}, "authorships": []},
    {"display_name": "Sabiston textbook of surgery: a review of the 21st edition", "publication_year": 2022,
     "best_oa_location": {"pdf_url": "https://journal.example.org/review.pdf"}, "authorships": []}]}
OPENLIBRARY = {"docs": [
    {"key": "/works/OL123W", "title": "Sabiston Textbook of Surgery", "author_name": ["Courtney M. Townsend"],
     "ebook_access": "borrowable", "ia": ["sabistontextbook0000unse"]},
    {"key": "/works/OL9W", "title": "Gray's Anatomy", "ebook_access": "public", "ia": ["graysanatomy00gray"]}]}


@pytest.fixture()
def replies(monkeypatch):
    """Answer any address from a table (no real network); every request still passes the app's link checks."""
    table: dict = {}
    asked = []

    def fetch(self, url, params=None, limit=fd.MAX_BYTES):
        import httpx
        self._check(httpx.Request("GET", url))
        asked.append((url, params))
        for key, value in table.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                body, ctype = value if isinstance(value, tuple) else (json.dumps(value).encode(), "application/json")
                if len(body) > limit:
                    raise RuntimeError("answer too big")
                return body, ctype, url
        return json.dumps({}).encode(), "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fetch)
    table["asked"] = None
    table.pop("asked")
    return table, asked


# ------------------------------------------------------------------ the screenshot: a commercial textbook
def test_textbook_off_topic_results_are_weak_and_help_is_given(replies, settings):
    table, _asked = replies
    table["api.openalex.org"] = OPENALEX_OFF_TOPIC
    table["openlibrary.org/search.json"] = OPENLIBRARY
    res = fd.search(SABISTON, "any", ["openalex", "openlibrary"], settings)
    good = res.good
    assert [f.title for f in good] == ["Sabiston textbook of surgery: a review of the 21st edition"]
    weak = [f for f in res.files if f.match < fd.WEAK]
    assert {f.title for f in weak} >= {"Güncel Cerrahi Tedavi"}          # other books: hidden by default
    assert res.suggestions[0] == "Sabiston Textbook of Surgery"             # a shorter search to try
    assert res.borrow == [("Sabiston Textbook of Surgery", "https://openlibrary.org/works/OL123W")]
    names = [n for n, _u, _w in res.places]
    assert "WorldCat – in a library near you" in names and "Google Books" in names
    assert all(u.startswith("https://") for _n, u, _w in res.places)
    assert "weak" in fd.describe(res)


@pytest.mark.parametrize("query,title,author,low,high", [
    (SABISTON, "Sabiston Textbook of Surgery", "", 0.99, 1.0),
    (SABISTON, "Case presentation on a rare cause of small bowel obstruction", "", 0.0, 0.0),
    (SABISTON, "Güncel Cerrahi Tedavi", "", 0.0, 0.0),
    ("solar cell efficiency", "Solar cell efficiency tables (version 64)", "M. Green", 0.9, 0.97),   # (Phase 33:
    ("surgical anatomy", "Surgery and anatomy", "", 0.9, 0.95),   # 100 % only for the exact title; surgical ~ surgery)
    ("bhagavad gita", "The Bhagavad-Gītā", "", 1.0, 1.0),                        # accents and hyphens
    ("rabindranath tagore poems", "Gitanjali", "Tagore, Rabindranath", 0.3, 0.45)])     # (still "good": 60 % found)
def test_match_score(query, title, author, low, high):
    assert low <= fd.match_score(query, title, author) <= high


def test_simpler_searches():
    assert fd.simpler_searches(SABISTON)[0] == "Sabiston Textbook of Surgery"
    assert fd.simpler_searches("Harrison's Principles of Internal Medicine 21st edition 9781264268504")[0] == \
        "Harrison's Principles of Internal Medicine"
    assert fd.simpler_searches("solar") == []


# ------------------------------------------------------------------ OWASP: A10 server-side request forgery
@pytest.mark.parametrize("url", ["http://0x7f.0.0.1/", "http://127.1/", "http://2130706433/", "http://017700000001/",
                                 "http://0177.0.0.1/", "https://evil.onion/x",
                                 "https://a.b\\@evil.org/", "https://user@evil.org/", "http://[::ffff:7f00:1]/"])
def test_odd_spellings_of_local_addresses_are_refused(url):
    assert not fd.safe_link(url)[0]


@pytest.mark.parametrize("ip,ok", [("8.8.8.8", True), ("10.0.0.1", False), ("100.64.1.1", False),
                                   ("::ffff:10.0.0.1", False), ("2002:c0a8:0101::1", False),   # 6to4 of 192.168.1.1
                                   ("64:ff9b::a00:1", False), ("2001:4860:4860::8888", True), ("fe80::1", False),
                                   ("fd00::1", False), ("0.0.0.0", False), ("255.255.255.255", False)])
def test_addresses(ip, ok):
    assert fd._ip_ok(ip) is ok


def test_connections_are_pinned_to_the_checked_address(monkeypatch):
    seen = []

    def connect(self, host, port, *a, **k):
        seen.append(host)
        raise httpcore.ConnectError("test: no network")
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    answers = iter([[(2, 1, 6, "", ("93.184.216.34", 443))], [(2, 1, 6, "", ("192.168.1.1", 443))]])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: next(answers))
    net = fd.Net()
    assert net.pinned
    with pytest.raises(Exception):
        net.get("https://files.example.net/a.pdf")
    assert seen == ["93.184.216.34"]                 # connected to the address it checked, never the name again
    with pytest.raises(fd.Refused):                  # the same name now points inside (DNS rebinding): refused
        net.get("https://files.example.net/a.pdf")
    assert seen == ["93.184.216.34"]
    net.close()


def test_tls_is_always_checked_for_searches(settings):
    settings.verify_ssl = False                      # (downloads may be set to ignore certificates…)
    net = fd.Net(settings)
    ctx = net.client._transport._pool._ssl_context
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname   # …searches never do
    net.close()


def test_http_only_on_your_own_network(monkeypatch):
    import httpx
    net = fd.Net()
    with pytest.raises(fd.Refused, match="unencrypted"):
        net._check(httpx.Request("GET", "http://files.example.net/a.pdf"))
    net.close()
    assert fd.Net(allow_http=True)._check(httpx.Request("GET", "http://files.example.net/a.pdf")) is None


def test_answer_size_is_limited(server):
    Handler.static["/big.json"] = (b"[" + b"1," * 5000 + b"1]", "application/json")
    net = fd.Net(allow_host="127.0.0.1", resolve=False)
    with pytest.raises(RuntimeError, match="too big"):
        net.get(server + "/big.json", limit=1000)
    assert len(net.get(server + "/big.json")) == 10003
    net.close()


def test_xml_with_a_dtd_is_refused():
    bomb = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]><a>&lol2;</a>'
    with pytest.raises(RuntimeError, match="DTD"):
        fd.safe_xml(bomb)
    with pytest.raises(RuntimeError):
        fd.safe_xml(b'<a><!ENTITY x SYSTEM "file:///C:/Windows/win.ini"></a>')
    assert fd.safe_xml(b"<a><b>ok</b></a>").find("b").text == "ok"


def test_search_words_never_change_the_website():
    tpl = "https://lib.example.net/search?q={q}"
    url = fd.fill(tpl, "x@evil.org/../ #&admin=1")
    assert url.startswith("https://lib.example.net/search?q=") and "evil.org/" not in url.split("?q=")[0]
    assert "%40evil.org" in url and "%26admin" in url
    assert not fd.check_source({"name": "x", "kind": "site", "url": "https://{q}.example.net/"})[0]
    assert not fd.check_source({"name": "x", "kind": "browser", "url": "javascript:alert({q})"})[0]
    assert not fd.check_source({"name": "x", "kind": "site", "url": "https://lib.example.net/search"})[0]   # no {q}


# ------------------------------------------------------------------ your own sources
def test_check_source_rules():
    ok, why, s = fd.check_source({"name": "Library", "kind": "site", "url": "https://lib.example.net/s?q={q}"})
    assert ok and s["id"] and s["on"] and not s["lan"]
    assert "https" in fd.check_source({"name": "x", "kind": "site", "url": "http://lib.example.net/s?q={q}"})[1]
    assert "own network" in fd.check_source({"name": "x", "kind": "searxng", "url": "http://192.168.1.5:8080"})[1]
    assert fd.check_source({"name": "NAS", "kind": "searxng", "url": "http://192.168.1.5:8080", "lan": True})[0]
    assert not fd.check_source({"name": "x", "kind": "browser", "url": "http://192.168.1.5/?q={q}", "lan": True})[0]
    assert not fd.check_source({"name": "", "kind": "site", "url": "https://lib.example.net/s?q={q}"})[0]
    assert not fd.check_source({"name": "x", "kind": "shell", "url": "https://lib.example.net/s?q={q}"})[0]


def test_from_a_search_done_in_the_browser():
    assert fd.from_browser_address("https://lib.example.net/search?query=test&page=1", "test") == \
        "https://lib.example.net/search?query={q}&page=1"
    assert fd.from_browser_address("https://lib.example.net/find/test/", "test") == "https://lib.example.net/find/{q}/"
    with pytest.raises(ValueError):
        fd.from_browser_address("https://lib.example.net/search?query=other", "test")


def test_discover_a_websites_search(replies):
    table, _asked = replies
    table["lib.example.net/opensearch.xml"] = (b"""<?xml version="1.0"?>
<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/"><ShortName>Example Library</ShortName>
<Url type="text/html" template="https://lib.example.net/search?q={searchTerms}&amp;p={startPage?}"/>
<Url type="application/rss+xml" template="/feed?q={searchTerms}&amp;n={count}"/></OpenSearchDescription>""",
                                               "application/opensearchdescription+xml")
    table["lib.example.net"] = (b'<html><head><link rel="search" type="application/opensearchdescription+xml" '
                                b'href="/opensearch.xml"></head></html>', "text/html")
    src = fd.discover_site("lib.example.net")
    assert src["name"] == "Example Library" and src["kind"] == "site"
    assert src["url"] == "https://lib.example.net/feed?q={q}&n=20"               # the RSS one is preferred
    table.clear()
    table["nosearch.example.net"] = (b"<html><head></head></html>", "text/html")
    with pytest.raises(ValueError, match="OpenSearch"):
        fd.discover_site("https://nosearch.example.net")
    with pytest.raises(fd.Refused):
        fd.discover_site("http://192.168.0.1/")


@pytest.mark.parametrize("body,ctype", [
    (b'<rss><channel><item><title>Report 2024</title><link>https://f.example.net/r.pdf</link></item>'
     b'<item><title>x</title><enclosure url="https://f.example.net/song.mp3"/></item></channel></rss>', "application/rss+xml"),
    (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Report 2024</title>'
     b'<link href="https://f.example.net/r.pdf"/></entry></feed>', "application/atom+xml"),
    (b'{"hits": [{"title": "Report 2024", "url": "https://f.example.net/r.pdf"}]}', "application/json"),
    (b'<html><body><a href="/files/r.pdf">Report 2024</a> <a href="http://10.0.0.2/x.pdf">lan</a>'
     b'<a href="/about">About</a></body></html>', "text/html")])
def test_a_websites_results_in_any_format(replies, settings, body, ctype):
    table, _asked = replies
    ok, _w, src = fd.check_source({"name": "Lib", "kind": "site", "url": "https://f.example.net/s?q={q}"})
    settings.finder_custom = [src]
    table["f.example.net/s"] = (body, ctype)
    res = fd.search("report 2024", "documents", [f"my:{src['id']}"], settings)
    urls = [f.url for f in res.files]
    assert urls and urls[0].endswith("r.pdf") and all(u.startswith("https://f.example.net/") for u in urls)
    assert res.files[0].source == "Lib" and res.files[0].match == 1.0


def test_your_links_to_open_are_offered(settings):
    ok, _w, src = fd.check_source({"name": "My college library", "kind": "browser",
                                   "url": "https://opac.college.example.ac.in/search?q={q}"})
    settings.finder_custom = [src]
    res = fd.search("anatomy", "any", [], settings)
    assert ("My college library", "https://opac.college.example.ac.in/search?q=anatomy", "your link") in res.places


def test_searxng_refusing_apps_is_explained(replies, settings):
    table, _asked = replies
    ok, _w, src = fd.check_source({"name": "searx.example.net", "kind": "searxng", "url": "https://searx.example.net"})
    settings.finder_custom = [src]
    table["searx.example.net"] = RuntimeError("answered 403 (refused)")
    table["commons.wikimedia.org"] = RuntimeError("answered 403 (refused)")
    res = fd.search("annual report", "any", [f"my:{src['id']}", "commons"], settings)
    assert "isn't a SearXNG server that lets apps search" in res.problems["searx.example.net"]   # (Phase 32 wording)
    assert res.retire == [f"my:{src['id']}"]                              # Phase 33: switched off by the page
    assert "contact" in res.needs["Wikimedia Commons"] and "Wikimedia Commons" not in res.problems  # via Openverse
    settings.finder_contact = "me@example.org"
    res = fd.search("annual report", "any", ["commons"], settings)
    assert "even with your contact" in res.problems["Wikimedia Commons"]
    settings.finder_contact = "me@example.org"
    assert "me@example.org" in fd.user_agent(settings, contact=True) and fd.user_agent().startswith("Rangvo/")   # (Phase 99: the app's name)
    assert "me@example.org" not in fd.user_agent(settings)            # Phase 32: only Wikimedia gets your contact


# ------------------------------------------------------------------ sources found automatically
def _sign(data: bytes):
    from Cryptodome.PublicKey import ECC
    from Cryptodome.Signature import eddsa
    k = ECC.generate(curve="ed25519")
    return base64.b64encode(eddsa.new(k, "rfc8032").sign(data)).decode(), \
        base64.b64encode(k.public_key().export_key(format="raw")).decode()


def test_the_built_in_source_list_is_signed():
    found = fd.bundled_catalog()
    assert len(found) >= 5 and all(s["url"].startswith("https://") and s["auto"] for s in found)
    from udp.tools import resource_path
    data = resource_path("assets/finder_catalog.json").read_bytes()
    sig = (resource_path("assets") / "finder_catalog.json.sig").read_text()
    fd.verify_catalog(data, sig)
    with pytest.raises(ValueError, match="signature"):
        fd.verify_catalog(data.replace(b"core.ac.uk", b"evil.example"), sig)        # changed: refused
    other_sig, _key = _sign(data)
    with pytest.raises(ValueError, match="signature"):
        fd.verify_catalog(data, other_sig)                                        # signed by someone else: refused


def test_a_signed_list_cannot_add_local_or_unencrypted_sources():
    cat = {"v": 1, "sources": [
        {"id": "a", "name": "LAN", "kind": "site", "url": "http://192.168.1.1/s?q={q}", "lan": True},
        {"id": "b", "name": "Plain", "kind": "site", "url": "http://lib.example.net/s?q={q}"},
        {"id": "c", "name": "Good", "kind": "site", "url": "https://lib.example.net/s?q={q}"},
        {"id": "d", "name": "Link", "kind": "browser", "url": "https://x.example.net/?q={q}"}]}
    data = json.dumps(cat).encode()
    sig, key = _sign(data)
    got = fd._catalog_sources(fd.verify_catalog(data, sig, key))
    assert [s["name"] for s in got] == ["Good", "Link"]
    assert got[0]["on"] is False and got[1]["on"] is True          # a search stays off, a link to open is shown


def test_public_searxng_servers_are_found_and_tried(replies, settings):
    table, asked = replies
    table["searx.space"] = {"instances": {
        "https://good.example.net/": {"network_type": "normal", "http": {"status_code": 200},
                                      "timing": {"search": {"all": {"median": 0.4}}}},
        "https://nojson.example.net/": {"network_type": "normal", "timing": {"search": {"all": {"median": 0.2}}}},
        "http://plain.example.net/": {"network_type": "normal"},
        "https://hidden.onion/": {"network_type": "tor"}}}
    table["good.example.net/search"] = {"results": []}
    table["nojson.example.net/search"] = RuntimeError("answered 403 (refused)")
    found = fd.discover_searx(settings)
    assert [s["url"] for s in found] == ["https://good.example.net"]
    assert found[0]["on"] is False and found[0]["auto"]
    assert not any("plain.example.net" in u or "onion" in u for u, _p in asked)


def test_refresh_found_weekly_and_keeps_your_choices(replies, settings, monkeypatch):
    monkeypatch.setattr(fd, "discover_searx", lambda s, stop=None: [])
    settings.finder_found, settings.finder_checked = [], 0
    found, new = fd.refresh_found(settings)
    assert len(found) >= 5 and len(new) == len(found)
    settings.finder_found[0]["on"] = True
    found2, new2 = fd.refresh_found(settings)                     # within a week: nothing is fetched again
    assert new2 == [] and found2[0]["on"] is True
    found3, new3 = fd.refresh_found(settings, force=True)
    assert new3 == [] and found3[0]["on"] is True                 # what you switched on stays on


# ------------------------------------------------------------------ settings from Phase 29, and the page
def test_old_settings_are_moved_over(app, settings):
    from udp.gui.finder_page import FinderPage
    settings.finder_sources = ["archive", "searxng"]
    settings.finder_searx_url = "https://searx.example.net"
    settings.finder_known = []
    settings.finder_auto = False
    FinderPage(object(), settings)
    assert settings.finder_searx_url == ""
    assert settings.finder_custom[0]["kind"] == "searxng" and settings.finder_custom[0]["url"] == "https://searx.example.net"
    assert f"my:{settings.finder_custom[0]['id']}" in settings.finder_sources
    assert {"openlibrary", "europepmc", "semanticscholar", "oapen"} <= set(settings.finder_sources)
    settings.finder_sources.remove("oapen")
    FinderPage(object(), settings)
    assert "oapen" not in settings.finder_sources                 # switched off by you: stays off


def test_page_hides_weak_matches_and_helps(app, settings, replies):
    from udp.gui.finder_page import FinderPage, SourcesDialog
    table, _asked = replies
    table["api.openalex.org"] = OPENALEX_OFF_TOPIC
    table["openlibrary.org/search.json"] = OPENLIBRARY
    settings.finder_sources = ["openalex", "openlibrary"]
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_weak = False
    settings.finder_previews = False
    page = FinderPage(object(), settings)
    page.query.setText(SABISTON)
    page.search()
    end = time.time() + 10
    while time.time() < end and page._stop is not None:
        app.processEvents()
        time.sleep(0.02)
    assert page.table.rowCount() == 1                               # only the real match is shown
    assert not page.help.isHidden() and "No free copy" not in page.help_msg.text()
    texts = [page.help_grid.itemAt(i).widget().text() for i in range(page.help_grid.count())]
    assert "Search: Sabiston Textbook of Surgery" in texts
    assert any(t.startswith("Borrow free: Sabiston") for t in texts) and "WorldCat – in a library near you" in texts
    page.weak.setChecked(True)
    assert page.table.rowCount() == 3                               # weak ones on request
    dlg = SourcesDialog(page, settings)
    keys = [dlg.list.item(i).data(0x0100) for i in range(dlg.list.count())]
    assert "openalex" in keys and "oapen" in keys
    dlg.reject()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


# ------------------------------------------------------------------ the download itself is pinned too
def test_a_find_files_download_never_reaches_this_pc(server, settings, tmp_path):
    from udp.engine.http_engine import HttpDownloader
    from udp.models import DownloadItem
    Handler.static["/f/real2.pdf"] = (b"%PDF-1.4\n" + b"x" * 3000, "application/pdf")
    settings.download_dir = str(tmp_path)
    settings.max_retries = 1
    ok = DownloadItem(url=server + "/f/real2.pdf", save_dir=str(tmp_path), filename="a.pdf")
    assert os.path.getsize(HttpDownloader(ok, settings).run()) == 3009         # a normal download: works
    item = DownloadItem(url=server + "/f/real2.pdf", save_dir=str(tmp_path), filename="b.pdf", public_only=True)
    with pytest.raises(Exception) as e:                                       # from Find Files: refused
        HttpDownloader(item, settings).run()
    assert "private network" in str(e.value) or "refused" in str(e.value).lower()
    assert not os.path.exists(tmp_path / "b.pdf")
