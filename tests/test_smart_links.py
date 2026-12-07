"""Phase 9: web pages, streams, cloud shares, papers, link parsing."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from udp import resolvers
from udp.db import Database
from udp.detect import detect_kind
from udp.manager import DownloadManager
from udp.models import Status
from udp.resolvers import cloud_direct_url, doi_of, pdf_in_html
from udp.tools import ffmpeg_exe
from udp.utils import extract_urls

from .conftest import Handler

PDF = b"%PDF-1.4\n" + b"0" * 5000 + b"\n%%EOF"


def wait(items, timeout=60):
    end = time.time() + timeout
    while time.time() < end and not all(i.status in ("completed", "failed") for i in items):
        time.sleep(0.1)


@pytest.fixture()
def mgr(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "s.db"))
    yield m
    m.shutdown()


# ---------------------------------------------------------------- parsing & detection
def test_extract_urls_understands_magnets_dois_arxiv():
    got = extract_urls("paper doi:10.1038/nphys1170, also 10.1126/science.169.3946.635 and "
                       "arXiv:2101.00001v2 plus magnet:?xt=urn:btih:ABC&dn=x and "
                       "file:///C:/Users/me/ubuntu.torrent and https://doi.org/10.1/x")
    assert got == ["https://doi.org/10.1038/nphys1170", "https://doi.org/10.1126/science.169.3946.635",
                   "https://arxiv.org/abs/2101.00001v2", "magnet:?xt=urn:btih:ABC&dn=x",
                   "file:///C:/Users/me/ubuntu.torrent", "https://doi.org/10.1/x"]


def test_detect_kind():
    assert detect_kind("magnet:?xt=urn:btih:abc") == "torrent"
    assert detect_kind("https://x.org/debian.iso.torrent") == "torrent"
    assert detect_kind("https://cdn.x/live/master.m3u8?token=1") == "media"
    assert detect_kind("https://cdn.x/v/manifest.mpd") == "media"
    assert detect_kind("https://www.deviantart.com/artist/art/name-123") == "gallery"
    assert detect_kind("https://example.com/file.pdf") == "http"


def test_cloud_share_links():
    assert cloud_direct_url("https://drive.google.com/file/d/1AbCdEfGhIjKlM/view?usp=sharing") == \
        "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlM&export=download&confirm=t"
    assert cloud_direct_url("https://drive.google.com/open?id=1AbCdEfGhIjKlM").endswith(
        "id=1AbCdEfGhIjKlM&export=download&confirm=t")
    assert cloud_direct_url("https://docs.google.com/document/d/1AbCdEfGhIjK/edit") == \
        "https://docs.google.com/document/d/1AbCdEfGhIjK/export?format=pdf"
    assert cloud_direct_url("https://docs.google.com/spreadsheets/d/1AbCdEfGhIjK/edit#gid=0").endswith(
        "export?format=xlsx")
    assert cloud_direct_url("https://www.dropbox.com/s/abc123/book.pdf?dl=0") == \
        "https://www.dropbox.com/s/abc123/book.pdf?dl=1"
    assert "dl=1" in cloud_direct_url("https://www.dropbox.com/scl/fi/xyz/a.zip?rlkey=k&dl=0")
    assert cloud_direct_url("https://1drv.ms/b/s!AbCd").startswith("https://api.onedrive.com/v1.0/shares/u!")
    assert cloud_direct_url("https://github.com/u/r/blob/main/docs/paper.pdf") == \
        "https://github.com/u/r/raw/main/docs/paper.pdf"
    assert cloud_direct_url("https://gitlab.com/g/p/-/blob/main/a.pdf") == "https://gitlab.com/g/p/-/raw/main/a.pdf"
    assert cloud_direct_url("https://example.com/a.pdf") is None


def test_doi_and_pdf_meta_parsing():
    assert doi_of("https://doi.org/10.1038/s41586-020-2649-2") == "10.1038/s41586-020-2649-2"
    assert doi_of("doi:10.1000/xyz") == "10.1000/xyz"
    assert doi_of("https://example.com") is None
    html = '<meta name="citation_pdf_url" content="/content/paper.full.pdf">'
    assert pdf_in_html(html, "https://www.biorxiv.org/content/1v1") == "https://www.biorxiv.org/content/paper.full.pdf"
    html2 = '<link rel="alternate" type="application/pdf" href="https://x.org/p.pdf">'
    assert pdf_in_html(html2, "https://x.org/a") == "https://x.org/p.pdf"


# ------------------------------------------------------------------- web pages
def test_page_with_video_downloads_the_video(server, mgr, sample_video):
    Handler.static["/sl/clip.mp4"] = (sample_video.read_bytes(), "video/mp4")
    Handler.pages["/page/news-article"] = ("<html><head><title>City News Clip</title></head><body><p>story</p>"
                                           "<video controls src='/sl/clip.mp4'></video></body></html>")
    it = mgr.add(f"{server}/page/news-article")
    assert it.kind == "http"                 # looks like a normal link…
    wait([it])
    assert it.status == Status.COMPLETED.value, it.error
    assert it.kind == "media" and it.filename == "City News Clip.mp4"   # …but the video was taken
    assert not any(n.endswith(".html") for n in os.listdir(it.save_dir))


def test_journal_page_downloads_its_pdf(server, mgr):
    Handler.static["/sl/files/study.pdf"] = (PDF, "application/pdf")
    Handler.pages["/page/article"] = ('<html><head><meta name="citation_title" content="A Study">'
                                      '<meta name="citation_pdf_url" content="/sl/files/study.pdf"></head></html>')
    it = mgr.add(f"{server}/page/article")
    wait([it])
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename == "study.pdf" and Path(it.path).read_bytes() == PDF
    assert it.category == "Documents" and it.page_url.endswith("/page/article")


def test_plain_page_gives_clear_error_and_html_links_still_work(server, mgr):
    Handler.pages["/page/nothing"] = "<html><body><p>just text</p></body></html>"
    Handler.pages["/page/saved.html"] = "<html><body>keep me</body></html>"
    bad = mgr.add(f"{server}/page/nothing")
    ok = mgr.add(f"{server}/page/saved.html")
    wait([bad, ok])
    assert bad.status == Status.FAILED.value and "web page, not a file" in bad.error
    assert "Link Grabber" in bad.error
    assert ok.status == Status.COMPLETED.value and Path(ok.path).read_text() == "<html><body>keep me</body></html>"


def test_hls_stream_link(server, mgr, sample_video, tmp_path):
    hls = tmp_path / "hls"
    hls.mkdir()
    subprocess.run([ffmpeg_exe(), "-v", "error", "-i", str(sample_video), "-c", "copy", "-hls_time", "1",
                    "-hls_playlist_type", "vod", "-hls_segment_filename", str(hls / "seg%02d.ts"),
                    str(hls / "index.m3u8")], check=True)
    for f in hls.iterdir():
        ctype = "application/vnd.apple.mpegurl" if f.suffix == ".m3u8" else "video/mp2t"
        Handler.static[f"/hls/{f.name}"] = (f.read_bytes(), ctype)
    it = mgr.add(f"{server}/hls/index.m3u8")
    assert it.kind == "media"
    wait([it])
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename.endswith(".mp4") and os.path.getsize(it.path) > 20_000


# ---------------------------------------------------------------------- papers
def test_doi_open_access_via_openalex(server, mgr, monkeypatch):
    monkeypatch.setattr(resolvers, "OPENALEX", f"{server}/openalex")
    Handler.static["/sl/oa/paper.pdf"] = (PDF, "application/pdf")
    work = {"title": "Deep Learning for <i>Protein</i> Folding: A Review",
            "best_oa_location": {"pdf_url": f"{server}/sl/oa/paper.pdf"}}
    Handler.static["/openalex/works/doi:10.5555/demo.123"] = (json.dumps(work).encode(), "application/json")
    it = mgr.add("https://doi.org/10.5555/demo.123")
    wait([it])
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename == "Deep Learning for Protein Folding_ A Review.pdf"
    assert Path(it.path).read_bytes() == PDF and it.note == "open access"


def test_doi_without_free_copy_explains_why(server, mgr, monkeypatch):
    monkeypatch.setattr(resolvers, "OPENALEX", f"{server}/openalex")
    monkeypatch.setattr(resolvers, "pdf_from_page", lambda *a, **k: None)    # publisher page: paywalled
    Handler.static["/openalex/works/doi:10.5555/closed"] = (json.dumps({"title": "Closed"}).encode(),
                                                            "application/json")
    it = mgr.add("10.5555/closed".join(["https://doi.org/", ""]))
    wait([it])
    assert it.status == Status.FAILED.value
    assert "No free, legal copy" in it.error and "logged in" in it.error


def test_arxiv_link_becomes_pdf_with_title(settings, monkeypatch, server):
    monkeypatch.setattr(resolvers, "ARXIV_API", f"{server}/arxiv-api")
    atom = ("<feed><title>ArXiv Query</title><entry><title>Attention Is All\n  You Need</title></entry></feed>")
    Handler.static["/arxiv-api"] = (atom.encode(), "application/atom+xml")
    r = resolvers.resolve_arxiv("https://arxiv.org/abs/1706.03762v7", settings)
    assert r.url == "https://arxiv.org/pdf/1706.03762v7"
    assert r.filename == "Attention Is All You Need (arXiv 1706.03762).pdf"


# ----------------------------------------------------------------- grabber coverage
def test_grabber_finds_ebooks_torrents_papers_and_rendered_links():
    from udp.grabber import links_from_html, links_from_list
    html = ('<a href="/b/novel.azw3">A</a><a href="/b/comic.cbz">C</a><a href="/b/old.djvu">D</a>'
            '<a href="/t/debian.iso.torrent">T</a><a href="magnet:?xt=urn:btih:abc&amp;dn=Debian+12">M</a>'
            '<a href="https://doi.org/10.1038/nphys1170">paper</a><a href="https://arxiv.org/abs/1706.03762">arxiv</a>'
            '<a href="https://www.deviantart.com/artist/art/name-123">art</a><a href="/about">about</a>')
    by = {l.url: l for l in links_from_html(html, "https://site.test/list")}
    assert by["https://site.test/b/novel.azw3"].category == "eBooks"
    assert by["https://site.test/b/comic.cbz"].category == "eBooks"
    assert by["https://site.test/b/old.djvu"].category == "eBooks"
    assert by["https://site.test/t/debian.iso.torrent"].kind == "torrent"
    assert by["magnet:?xt=urn:btih:abc&dn=Debian+12"].name == "Debian 12"
    assert by["https://doi.org/10.1038/nphys1170"].category == "Documents"
    assert by["https://arxiv.org/abs/1706.03762"].category == "Documents"
    assert by["https://www.deviantart.com/artist/art/name-123"].kind == "gallery"
    assert "https://site.test/about" not in by
    # links from a JavaScript-built page, sent by the browser extension
    got = links_from_list(["https://cdn.site/x/book.epub", "https://cdn.site/img/a.jpg",
                           "https://cdn.site/v/master.m3u8", "https://site.test/"], "https://site.test/")
    assert [l.kind for l in got] == ["http", "media"]
