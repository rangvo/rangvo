"""Phase 43 – Global search of your own files: the ranking core (`search_index.find`) and the command-palette
(`gui/global_search.GlobalSearch`). No network; records are plain stand-ins."""
import os
import tempfile
import types

import pytest

from udp.search_index import find


def _dl(**k):
    k.setdefault("page_url", "")
    k.setdefault("status", "completed")
    k.setdefault("category", "")
    return types.SimpleNamespace(**k)


def _bk(**k):
    k.setdefault("tags", [])
    k.setdefault("author", "")
    return types.SimpleNamespace(**k)


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def test_all_words_must_match_and_name_matches_rank_higher():
    downloads = [_dl(path="/x/Quantum Field Theory.pdf", filename="Quantum Field Theory.pdf", url="https://a/q", id="d1"),
                 _dl(path="/x/notes.txt", filename="notes.txt", url="https://a/quantum-stuff", id="d2")]
    hits = find("quantum", downloads, [])
    assert [h.title for h in hits] == ["Quantum Field Theory.pdf", "notes.txt"]   # name match ranks above url match
    assert find("quantum theory", downloads, []) and all(
        h.title == "Quantum Field Theory.pdf" for h in find("quantum theory", downloads, []))   # both words → one hit
    assert find("quantum banana", downloads, []) == []                            # a missing word → nothing


def test_a_file_in_both_download_and_library_is_shown_once():
    shared = "/x/Deep Learning.pdf"
    downloads = [_dl(path=shared, filename="Deep Learning.pdf", url="https://a/dl", id="d1")]
    books = [_bk(path=shared, title="Deep Learning", author="Goodfellow", id="b1")]
    hits = find("deep learning", downloads, books)
    assert len(hits) == 1 and hits[0].source == "Library"                         # the Library entry wins


def test_unfinished_download_is_found_without_a_file():
    downloads = [_dl(path="", filename="big movie.mkv", url="https://v/m", status="downloading", id="d1")]
    hits = find("movie", downloads, [])
    assert len(hits) == 1 and hits[0].source == "Download" and hits[0].status == "downloading"
    assert hits[0].exists is False


def test_tags_and_author_are_searchable():
    books = [_bk(path="/l/x.epub", title="Untitled", author="Tagore", tags=["poetry", "bengali"], id="b1")]
    assert find("tagore", [], books) and find("bengali", [], books) and find("poetry", [], books)
    assert find("spanish", [], books) == []


def test_empty_query_returns_nothing():
    assert find("", [_dl(path="/x/a.pdf", filename="a.pdf", id="d")], []) == []
    assert find("   ", [], []) == []


# ---------------------------------------------------------------- the palette
def test_palette_searches_opens_and_routes(app):
    f = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    f.write(b"%PDF-1.4")
    f.close()
    try:
        from udp.gui.global_search import GlobalSearch
        book = _bk(path=f.name, title="My Report", id="b1")
        mgr = types.SimpleNamespace(list_items=lambda: [])
        lib = types.SimpleNamespace(all=lambda: [book])
        routed, went = [], []
        gs = GlobalSearch(None, mgr, lib, lambda p, w: routed.append((p, w)), lambda pg: went.append(pg))
        gs.box.setText("report")
        assert gs.list.count() == 1
        gs._open(gs.list.item(0))
        assert routed == [(f.name, "")]                                           # opened in its natural tool
        # an unfinished download routes to the Downloads page instead of opening a file
        mgr.list_items = lambda: [_dl(path="", filename="clip.mkv", url="https://v/c", status="queued", id="d9")]
        lib.all = lambda: []
        gs.box.setText("clip")
        gs._open(gs.list.item(0))
        assert went == ["downloads"]
    finally:
        os.unlink(f.name)
