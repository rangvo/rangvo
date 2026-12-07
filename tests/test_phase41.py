"""Phase 41 – more free Find Files sources: Zenodo, Standard Ebooks and CORE (full sources), plus Marginalia,
Wikisource, Smithsonian and NASA as legal "places" to look in the browser. No live network: each source's API is
stood in for by replacing Net.fetch, exactly like the earlier finder tests."""
import json

from udp import finder as fd


def _fake(monkeypatch, table, seen=None):
    def fetch(self, url, params=None, limit=fd.MAX_BYTES):
        if seen is not None:
            seen.append((url, dict(params or {}), dict(self.client.headers)))
        for key, value in table.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                if isinstance(value, bytes):
                    return value, "application/atom+xml", url
                return json.dumps(value).encode(), "application/json", url
        return b"{}", "application/json", url
    monkeypatch.setattr(fd.Net, "fetch", fetch)


ZENODO = {"hits": {"hits": [
    {"doi": "10.5281/zenodo.123", "links": {"html": "https://zenodo.org/record/123"},
     "metadata": {"title": "Neural Networks", "creators": [{"name": "Ada B"}], "publication_date": "2021-06-01",
                  "license": {"id": "cc-by-4.0"}},
     "files": [{"key": "paper.pdf", "size": 2048,
                "links": {"self": "https://zenodo.org/api/records/123/files/paper.pdf/content"}},
               {"key": "notes.xml", "links": {"self": "https://zenodo.org/x"}}]}]}}

CORE = {"results": [{"title": "Deep Study", "downloadUrl": "https://core.ac.uk/dl/1.pdf", "doi": "10.1000/core",
                     "yearPublished": 2020, "authors": [{"name": "C D"}]}]}

SE_FEED = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
           b'<entry><title>Pride and Prejudice</title><author><name>Jane Austen</name></author>'
           b'<link rel="http://opds-spec.org/acquisition/open-access" type="application/epub+zip" '
           b'href="/ebooks/jane-austen/pride-and-prejudice/downloads/pride.epub"/>'
           b'<link rel="alternate" type="text/html" href="/ebooks/jane-austen/pride-and-prejudice"/></entry>'
           b'<entry><title>Moby Dick</title><author><name>Herman Melville</name></author>'
           b'<link rel="http://opds-spec.org/acquisition/open-access" type="application/epub+zip" '
           b'href="/ebooks/herman-melville/moby-dick/downloads/moby.epub"/></entry></feed>')


def test_zenodo_parses_and_skips_metadata_files(monkeypatch, settings):
    _fake(monkeypatch, {"zenodo.org/api/records": ZENODO})
    res = fd.search("neural networks", "papers", ["zenodo"], settings)
    assert [f.source for f in res.files] == ["Zenodo"]
    f = res.files[0]
    assert f.ext == ".pdf" and f.doi == "10.5281/zenodo.123" and f.year == "2021" and "cc-by" in f.licence
    assert f.url.endswith("paper.pdf/content")                       # the metadata .xml file was skipped


def test_zenodo_is_not_used_for_programs(monkeypatch, settings):
    _fake(monkeypatch, {"zenodo.org/api/records": ZENODO})
    assert fd._zenodo(fd.Net(settings), "anything", "programs", None, 5) == []


def test_standard_ebooks_matches_the_words_and_fixes_relative_links(monkeypatch, settings):
    fd._SE_CACHE["entries"] = []                                     # don't reuse a cache from another test
    _fake(monkeypatch, {"standardebooks.org/feeds/opds/all": SE_FEED})
    res = fd.search("pride and prejudice", "ebooks", ["standardebooks"], settings)
    titles = [f.title for f in res.files]
    assert "Pride and Prejudice" in titles and "Moby Dick" not in titles    # only the matching book
    f = [f for f in res.files if f.title == "Pride and Prejudice"][0]
    assert f.url == "https://standardebooks.org/ebooks/jane-austen/pride-and-prejudice/downloads/pride.epub"
    assert f.ext == ".epub"


def test_core_asks_for_a_key_then_uses_it_only_for_core(monkeypatch, settings):
    settings.finder_core_key = ""
    _fake(monkeypatch, {"api.core.ac.uk": CORE})
    res = fd.search("deep study", "papers", ["core"], settings)
    assert "CORE" in res.needs and "key" in res.needs["CORE"] and not res.files
    settings.finder_core_key = "mykey123"
    seen = []
    _fake(monkeypatch, {"api.core.ac.uk": CORE, "api.openalex.org": {"results": []}}, seen)
    res = fd.search("deep study", "papers", ["core", "openalex"], settings)
    assert any(f.source == "CORE" and f.doi == "10.1000/core" for f in res.files)
    core_hdrs = [h for u, _p, h in seen if "core.ac.uk" in u][-1]
    other = [h for u, _p, h in seen if "openalex" in u][-1]
    assert core_hdrs.get("authorization") == "Bearer mykey123" and "authorization" not in other


def test_core_key_is_stored_encrypted():
    from udp import config
    assert "finder_core_key" in config.SECRET_FIELDS


def test_new_sources_registered_and_ticked_by_default():
    from udp.config import Settings
    for key in ("zenodo", "core", "standardebooks"):
        assert key in fd.SOURCES and key in Settings().finder_sources


def test_new_places_are_offered():
    names = [p[0] for p in fd.PLACES]
    assert any("Marginalia" in n for n in names)
    assert any("Wikisource" in n for n in names)
    assert any("Smithsonian" in n for n in names)
    assert any("NASA" in n for n in names)
    # the places build safe https links with the words put in safely
    got = fd.places_for("taj mahal", "images")
    assert any("si.edu/search?edan_q=taj+mahal" in url for _n, url, _w in got)
    assert all(url.startswith("https://") for _n, url, _w in got)
