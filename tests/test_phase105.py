"""Phase 105 – Find Files reach: the list grows while the sources answer (and shows what earlier searches found at
once, kept 7 days on this PC), the files you can see are looked at (first 2 KB: a real file? its size? can it
resume?), the same file under two addresses is shown once (name + size), the publisher's checksum is compared after
the download, "In your Library", the Internet Archive's torrent for big items, GitHub Releases, the Digital Library of
India, the personal-use web sources (DuckDuckGo, open folders, SourceForge – finder_personal.py), shadow libraries and
pirate sites left out, CORE ticked only with its key, and "Check sources"."""
import json
import time

import httpx
import pytest

from udp import finder as fd
from udp import finder_personal as fpers

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


def _found(url, name="", **kw):
    name = name or url.rsplit("/", 1)[-1]
    return fd.Found(title=kw.pop("title", name), url=url, name=name, ext=fd.ext_of(name), source=kw.pop("source", "X"),
                    **kw)


def _canned(monkeypatch, answers: dict):
    """Net.get answers by the first key found in the address; anything else is refused like an unknown site."""
    asked = []

    def get(self, url, params=None, limit=fd.MAX_BYTES):
        self._check(httpx.Request("GET", url))
        asked.append((url, params))
        for key, val in answers.items():
            if key in url:
                val = val(url, params) if callable(val) else val
                if isinstance(val, Exception):
                    raise val
                return val if isinstance(val, bytes) else json.dumps(val).encode()
        raise RuntimeError("unexpected address " + url)
    monkeypatch.setattr(fd.Net, "get", get)
    return asked


# ================================================================== first bytes
def test_a_pdf_may_start_later_and_html_traps_are_caught():
    assert fd.sniff(b"\r\n\x00junk%PDF-1.7\n", ".pdf")[0] == "ok"
    assert fd.sniff(b"x" * 900 + b"%PDF-1.4", ".pdf")[0] == "ok"          # within the first 1024 bytes
    assert fd.sniff(b"x" * 1100 + b"%PDF-1.4", ".pdf")[0] == "mismatch"
    assert fd.sniff(b"  \n<!DOCTYPE html><p>%PDF-1.4", ".pdf")[0] == "web page"
    assert fd.sniff(b"\x1a\x45\xdf\xa3....", ".mkv")[0] == "ok" and fd.sniff(b"fLaC", ".flac")[0] == "ok"
    assert fd.sniff(b"MZ\x90\x00", ".pdf")[0] == "disguised"


def test_the_quick_look_tells_size_name_and_resume(monkeypatch):
    sent = {}

    def handler(request):
        sent["range"] = request.headers.get("Range")
        return httpx.Response(206, content=b"%PDF-1.7" + b"\0" * 4000,
                              headers={"Content-Range": "bytes 0-2047/123456", "Accept-Ranges": "bytes",
                                       "Content-Disposition": "attachment; filename*=UTF-8''Gita%20Bengali.pdf"})

    real = fd.Net.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        self.client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(fd.Net, "__init__", init)
    monkeypatch.setattr(fd, "resolves_public", lambda host: True)
    verdict, _msg, size, final, extra = fd.peek(_found("https://files.example.org/x.pdf"))
    assert verdict == "ok" and size == 123456 and final == "https://files.example.org/x.pdf"
    assert extra["resumable"] is True and extra["filename"] == "Gita Bengali.pdf" and extra["ms"] >= 0
    assert sent["range"] == f"bytes=0-{fd.SNIFF_BYTES - 1}"
    assert fd._disposition_name('attachment; filename="../../evil.exe"') == "evil.exe"
    assert fd._disposition_name("inline") == ""


# ================================================================== merging and order
def test_the_same_file_by_name_and_size_is_shown_once():
    a = _found("https://a.org/books/Gita.pdf", size=1000, source="A")
    b = _found("https://mirror.b.net/x/gita (1).pdf", "gita (1).pdf", size=1000, source="B", checksum="md5:" + "a" * 32)
    c = _found("https://c.org/gita.pdf", size=999, source="C")                      # another size: another file
    out = fd.arrange([a, b, c])
    assert len(out) == 2 and out[0].url == a.url and b.url in out[0].alt
    assert out[0].checksum == "md5:" + "a" * 32                                       # the sum it knew is kept


def test_the_language_you_chose_comes_first_when_the_match_is_the_same():
    x = _found("https://a.org/x.pdf", title="Gitanjali", language="")
    y = _found("https://a.org/y.pdf", title="Gitanjali", language="Bengali")
    assert [f.url for f in fd.arrange([x, y], "Bengali")] == [y.url, x.url]


def test_shadow_libraries_and_pirate_sites_are_left_out(monkeypatch):
    for u in ("https://libgen.is/book/x.pdf", "https://annas-archive.org/md5/1", "https://www.1337x.to/t/1",
              "https://sci-hub.se/10.1/x", "https://oceanofpdf.com/a.pdf"):
        assert fd.shadow_site(u), u
    for u in ("https://archive.org/download/x/x.pdf", "https://www.gutenberg.org/x.epub", "https://ytsmusic.com/a"):
        assert not fd.shadow_site(u), u
    monkeypatch.setitem(fd.SOURCES, "zz", ("Web", lambda net, q, k, e, lim: [
        _found("https://libgen.li/get/gita.pdf"), _found("https://a.org/gita.pdf"),
        _found("https://a.org/page.pdf", page="https://z-lib.io/book/1")], "test"))
    res = fd.search("gita", "any", ["zz"])
    assert [f.url for f in res.files] == ["https://a.org/gita.pdf"]


def test_the_list_grows_as_each_source_answers():
    def slow(net, q, k, e, lim):
        time.sleep(0.3)
        return [_found("https://b.org/gita.pdf", source="Slow")]
    fd.SOURCES["zz1"] = ("Fast", lambda net, q, k, e, lim: [_found("https://a.org/gita.pdf", source="Fast")], "t")
    fd.SOURCES["zz2"] = ("Slow", slow, "t")
    try:
        got = []
        res = fd.search("gita", "any", ["zz1", "zz2"], on_found=lambda label, files: got.append((label, files)))
    finally:
        fd.SOURCES.pop("zz1")
        fd.SOURCES.pop("zz2")
    assert [g[0] for g in got] == ["Fast", "Slow"] and len(res.files) == 2
    assert got[0][1][0] is not res.files[0] and got[0][1][0].url in {f.url for f in res.files}   # (copies)
    assert set(res.timing) == {"Fast", "Slow"} and res.timing["Slow"] >= 0.3


# ================================================================== sources
GH_SEARCH = {"items": [{"full_name": "videolan/vlc", "name": "vlc", "html_url": "https://github.com/videolan/vlc",
                        "license": {"spdx_id": "GPL-2.0"}, "description": "VLC media player", "topics": ["video"]},
                       {"full_name": "someone/norelease", "name": "norelease"}]}
GH_REL = {"tag_name": "3.0.21", "html_url": "https://github.com/videolan/vlc/releases/tag/3.0.21",
          "published_at": "2024-06-01T00:00:00Z",
          "assets": [{"name": "vlc-3.0.21.tar.xz", "size": 10, "browser_download_url":
                      "https://github.com/videolan/vlc/releases/download/3.0.21/vlc-3.0.21.tar.xz"},
                     {"name": "vlc-3.0.21-win64.exe", "size": 44_000_000, "digest": "sha256:" + "b" * 64,
                      "browser_download_url":
                      "https://github.com/videolan/vlc/releases/download/3.0.21/vlc-3.0.21-win64.exe"},
                     {"name": "vlc-3.0.21-win64.exe.asc", "size": 1, "browser_download_url":
                      "https://github.com/videolan/vlc/releases/download/3.0.21/vlc-3.0.21-win64.exe.asc"},
                     {"name": "x.zip", "browser_download_url": "https://evil.example/x.zip"}]}


def test_github_releases_with_their_checksum(monkeypatch):
    _canned(monkeypatch, {"/search/repositories": GH_SEARCH, "videolan/vlc/releases/latest": GH_REL,
                          "norelease/releases/latest": RuntimeError("answered 404")})
    res = fd.search("vlc", "programs", ["github"])
    assert not res.problems, res.problems
    exe = res.files[0]
    assert exe.name == "vlc-3.0.21-win64.exe" and exe.checksum == "sha256:" + "b" * 64 and exe.risky
    assert exe.licence == "GPL-2.0" and exe.year == "2024" and exe.source == "GitHub Releases"
    assert all(not f.url.endswith(".asc") and "evil.example" not in f.url for f in res.files)
    # GitHub's hourly allowance used up: "busy", not a fault
    _canned(monkeypatch, {"/search/repositories": RuntimeError("answered 403 (refused)")})
    res = fd.search("vlc", "programs", ["github"])
    assert not res.problems and "hourly" in res.busy["GitHub Releases"]
    assert fd._github(fd.Net(), "vlc", "audio", None, 5) == []                       # (not for music)


IA_META = {"metadata": {"title": "Gitanjali", "language": "ben"},
           "files": [{"name": "gitanjali.pdf", "format": "Text PDF", "size": "300000000", "sha1": "c" * 40,
                      "md5": "d" * 32},
                     {"name": "gitanjali_archive.torrent", "format": "Archive BitTorrent"}]}


def test_internet_archive_sums_torrent_and_the_digital_library_of_india(monkeypatch):
    asked = _canned(monkeypatch, {
        "advancedsearch": lambda url, p: {"response": {"docs": [{"identifier": "gitanjali" if "digitallibraryindia"
                                                                  not in dict(p)["q"] else "dli.123"}]}},
        "metadata/": IA_META})
    res = fd.search("গীতাঞ্জলি", "ebooks", ["archive"])
    f = res.files[0]
    assert f.checksum == "sha1:" + "c" * 40 and f.language == "Bengali"
    assert f.torrent == "https://archive.org/download/gitanjali/gitanjali_archive.torrent"
    qs = [dict(p)["q"] for u, p in asked if "advancedsearch" in u]
    assert any("collection:(digitallibraryindia)" in q for q in qs)
    assert any("dli.123" in u for u, _p in asked)                                   # its item was read too
    asked.clear()
    fd.search("solar cells", "papers", ["archive"])                                   # English: not asked
    assert not any("digitallibraryindia" in dict(p)["q"] for u, p in asked if "advancedsearch" in u)


def test_zenodo_gives_its_md5(monkeypatch):
    _canned(monkeypatch, {"zenodo.org/api/records": {"hits": {"hits": [{"metadata": {"title": "Solar data"},
        "files": [{"key": "solar.pdf", "size": 5, "checksum": "md5:" + "e" * 32,
                   "links": {"self": "https://zenodo.org/records/1/files/solar.pdf"}}]}]}}})
    res = fd.search("solar data", "any", ["zenodo"])
    assert res.files[0].checksum == "md5:" + "e" * 32


def test_searxng_asks_for_the_file_type_of_every_kind(monkeypatch, settings):
    asked = _canned(monkeypatch, {"searx.example.org/search": {"results": [
        {"url": "https://a.org/rain.mp3", "title": "Rain"}, {"url": "https://a.org/page.html", "title": "x"}]}})
    ok, _why, src = fd.check_source({"name": "Mine", "kind": "searxng", "url": "https://searx.example.org"})
    assert ok
    settings.finder_custom = [src]
    res = fd.search("rain", "audio", [f"my:{src['id']}"], settings)
    assert asked[-1][1]["q"].endswith("filetype:mp3") and [f.url for f in res.files] == ["https://a.org/rain.mp3"]


# ================================================================== personal-use sources
def test_duckduckgo_keeps_only_files_and_rests_when_told(monkeypatch):
    queries = []
    monkeypatch.setattr(fpers, "_ddg", lambda q, s=None, n=25: queries.append(q) or [
        ("https://uni.example.edu/notes/gita.pdf", "Gita notes"), ("https://blog.example.com/gita", "a page"),
        ("https://libgen.rs/gita.pdf", "pirated"), ("https://a.org/gita.epub", "Gita EPUB")])
    res = fd.search("bhagavad gita", "documents", ["duckduckgo"])
    assert [f.url for f in res.files] == ["https://uni.example.edu/notes/gita.pdf"]
    assert queries == ["bhagavad gita filetype:pdf", "bhagavad gita filetype:docx"]
    assert res.files[0].source == "DuckDuckGo" and "check who shares it" in res.files[0].note
    # DuckDuckGo says "slow down": quietly busy (not a fault) and it rests – the next search doesn't ask it
    monkeypatch.undo()
    monkeypatch.delenv("UDP_NO_WEB_SEARCH", raising=False)
    import ddgs
    from ddgs.exceptions import RatelimitException

    class Limited:
        def __init__(self, *a, **k):
            pass

        def text(self, *a, **k):
            raise RatelimitException("202 Ratelimit")
    monkeypatch.setattr(ddgs, "DDGS", Limited)
    fpers._paused["until"] = 0.0
    try:
        res = fd.search("gita", "documents", ["duckduckgo"])
        assert not res.problems and "slow down" in res.busy["DuckDuckGo"] and fpers.paused_for() > 500
        res = fd.search("gita", "documents", ["duckduckgo"])
        assert "resting" in res.busy["DuckDuckGo"]
    finally:
        fpers._paused["until"] = 0.0


FOLDER = b"""<html><head><title>Index of /pub/books/</title></head><body><h1>Index of /pub/books/</h1>
<a href="../">Parent Directory</a> <a href="Bhagavad_Gita_Arnold.pdf">Bhagavad_Gita_Arnold.pdf</a>
<a href="Solar_Cells.pdf">Solar_Cells.pdf</a> <a href="/other/Bhagavad_Gita.pdf">elsewhere</a>
<a href="http://other.example/Bhagavad_Gita.pdf">other site</a></body></html>"""


def test_open_folders_read_the_folder_and_keep_the_matching_files(monkeypatch):
    monkeypatch.setattr(fpers, "_ddg", lambda q, s=None, n=25: [("http://files.example.org/pub/books/",
                                                                  "Index of /pub/books")])
    monkeypatch.setattr(fd.Net, "fetch", lambda self, url, params=None, limit=fd.MAX_BYTES:
                        (FOLDER, "text/html", url))
    files = fpers._open_folders(fd.Net(), "bhagavad gita", "documents", fd.KIND_EXTS["documents"], 10)
    assert [f.url for f in files] == ["http://files.example.org/pub/books/Bhagavad_Gita_Arnold.pdf"]
    assert files[0].source == "Open folders" and files[0].page == "http://files.example.org/pub/books/"


SF_RSS = b"""<?xml version="1.0"?><rss xmlns:media="http://search.yahoo.com/mrss/"><channel>
<item><title><![CDATA[/1.2/tool-1.2-setup.exe]]></title>
<link>https://sourceforge.net/projects/mytool/files/1.2/tool-1.2-setup.exe/download</link>
<media:content url="https://sourceforge.net/projects/mytool/files/1.2/tool-1.2-setup.exe/download" filesize="2048">
<media:hash algo="md5">0123456789abcdef0123456789abcdef</media:hash></media:content></item>
<item><title>/README.txt</title><link>https://sourceforge.net/projects/mytool/files/README.txt/download</link></item>
</channel></rss>"""


def test_sourceforge_newest_files_with_md5(monkeypatch):
    _canned(monkeypatch, {"sourceforge.net/directory": b'<a href="/projects/mytool/">My tool</a>',
                          "projects/mytool/rss": SF_RSS})
    res = fd.search("my tool", "programs", ["sourceforge"])
    f = res.files[0]
    assert f.url.endswith("tool-1.2-setup.exe/download") and f.name == "tool-1.2-setup.exe" and f.size == 2048
    assert f.checksum == "md5:0123456789abcdef0123456789abcdef" and len(res.files) == 1


def test_the_personal_sources_are_their_own_file():
    assert {"duckduckgo", "openfolders", "sourceforge"} == fd.PERSONAL_KEYS
    assert "openfolders" in fd.START_OFF and "openfolders" not in fd.DEFAULT_SOURCES
    assert "duckduckgo" in fd.DEFAULT_SOURCES and "core" not in fd.DEFAULT_SOURCES
    import pathlib
    text = pathlib.Path(fd.__file__).read_text(encoding="utf-8")
    assert "except ImportError:" in text and "finder_personal" in text             # (a release without it works)


# ================================================================== files found before
def test_found_files_are_kept_seven_days(tmp_path):
    from udp import finder_cache as fc
    c = fc.Cache(tmp_path / "c.db")
    c.put([_found("https://a.org/g.pdf", title="Gitanjali", author="Rabindranath Tagore"),
           _found("https://a.org/b.epub", title="গীতাঞ্জলি"), _found("https://a.org/s.mp3", title="Rain sounds")])
    assert [f.title for f in c.similar("tagore gitanjali")] == ["Gitanjali"]
    assert [f.title for f in c.similar("গীতাঞ্জলি")] == ["গীতাঞ্জলি"]
    assert c.similar("rain", "documents") == [] and c.similar("rain")[0].earlier
    assert "earlier search today" in c.similar("rain")[0].note
    import sqlite3
    db = sqlite3.connect(c.path)
    with db:
        db.execute("update files set at=?", (time.time() - 8 * 86400,))
    db.close()
    assert c.similar("rain") == []
    c.prune()
    assert c.count() == 0
    c.put([_found("https://a.org/s.mp3", title="Rain sounds")])
    c.clear()
    assert c.count() == 0


# ================================================================== the page
class _M:
    def __init__(self):
        import threading
        self.items, self.lock, self.added = {}, threading.RLock(), []

    def add(self, url, **kw):
        self.added.append((url, kw))

        class It:
            pass
        it = It()
        it.url, it.status, it.id, it.page_url, it.created_at = url, "queued", str(len(self.added)), "", time.time()
        self.items[it.id] = it
        return it


def _page(settings, m=None, **kw):
    from udp.gui.finder_page import FinderPage
    settings.finder_known = list(fd.SOURCES)
    settings.finder_auto = False
    settings.finder_previews = False
    p = FinderPage(m or _M(), settings, **kw)
    p.resize(1366, 740)
    p.show()
    return p


def test_the_page_grows_keeps_ticks_and_shows_earlier_finds(app, settings, monkeypatch):  # noqa: F811
    import threading
    settings.finder_cache_on = True
    p = _page(settings)
    p.cache().put([_found("https://old.org/gita.pdf", title="Gita", source="Slow")])
    gate = threading.Event()

    def slow(net, q, k, e, lim):
        gate.wait(5)
        return [_found("https://b.org/gita2.pdf", title="Gita two", source="Slow")]
    monkeypatch.setitem(fd.SOURCES, "zz1", ("Fast", lambda n, q, k, e, lim: [
        _found("https://a.org/gita.pdf", title="Gita", source="Fast")], "t"))
    monkeypatch.setitem(fd.SOURCES, "zz2", ("Slow", slow, "t"))
    settings.finder_sources = ["zz1", "zz2"]
    p.query.setText("gita")
    p.search()
    assert p.files and p.files[0].earlier and "1 from earlier" in p.status.text()      # at once, before any answer
    assert wait(app, lambda: any(f.url == "https://a.org/gita.pdf" for f in p.files), 5)
    assert "1 of 2 sources answered" in p.status.text()
    from PySide6.QtCore import Qt
    r = next(i for i, f in enumerate(p.files) if f.url == "https://a.org/gita.pdf")
    p.table.item(r, 0).setCheckState(Qt.Checked)
    gate.set()
    assert wait(app, lambda: p._stop is None and len(p.files) >= 2, 5)
    assert [f.url for f in p._ticked()] == ["https://a.org/gita.pdf"]                  # your tick stayed
    assert "https://old.org/gita.pdf" not in {f.url for f in p.files}                # replaced by the answers
    assert wait(app, lambda: p.cache().count() >= 3, 5)                               # (kept for next time)


def test_visible_rows_are_looked_at_and_the_checksum_goes_with_the_download(app, settings, monkeypatch):  # noqa: F811
    from udp.gui import finder_page as fp
    settings.finder_check_visible = True
    looked = []

    def peek(f, s=None):
        looked.append(f.url)
        if "page" in f.url:
            return "web page", "the link opens a web page", None, f.url, {}
        return "ok", "", 5_000_000, f.url, {"resumable": True, "filename": "Real Name.pdf", "ms": 120}
    monkeypatch.setattr(fd, "peek", peek)
    monkeypatch.setattr(fd, "check", lambda f, s=None: ("ok", "", None, f.url))
    m = _M()
    p = _page(settings, m)
    res = fd.SearchResult(query="gita")
    res.files = [_found("https://a.org/gita.pdf", checksum="sha1:" + "c" * 40),
                 _found("https://a.org/page.pdf")] + [_found(f"https://a.org/{i}.pdf") for i in range(60)]
    p.res = res
    p._fill()
    assert wait(app, lambda: p.table.item(0, fp.C_STATE).text() == "✓ Real file · resumes", 5)
    assert p.table.item(1, fp.C_STATE).text() == "✗ A web page"
    assert p.table.item(0, fp.C_SIZE).text() == fd.size_text(p.files[0]) and p.files[0].name == "Real Name.pdf"
    assert wait(app, lambda: len(looked) > 4, 5) and len(looked) < 40                 # what you see, not all 62
    p.table.setCurrentCell(0, fp.C_TITLE)
    assert "real PDF" in p.panel.fields["Checked"].text() and "SHA1" in p.panel.fields["Checksum"].text()
    p.download([p.files[0]])
    assert wait(app, lambda: m.added, 5)
    assert m.added[0][1]["expected_checksum"] == "sha1:" + "c" * 40 and m.added[0][1]["filename"] == "Real Name.pdf"


def test_in_your_library_and_the_torrent_of_a_big_item(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import finder_page as fp

    class Book:
        title, path = "The Bhagavad Gita", str(tmp_path / "gita-arnold.epub")

    class Lib:
        def all(self):
            return [Book()]
    m = _M()
    p = _page(settings, m, library=lambda: Lib())
    res = fd.SearchResult(query="gita")
    big = _found("https://archive.org/download/g/g.epub", title="The Bhagavad Gita", size=900_000_000,
                 torrent="https://archive.org/download/g/g_archive.torrent")
    res.files = [big, _found("https://a.org/gita.pdf", title="The Bhagavad Gita")]   # (a PDF: another file)
    p.res = res
    p._fill()
    assert p.table.item(0, fp.C_STATE).text() == "✓ In your Library" and p.table.item(1, fp.C_STATE).text() == ""
    p.table.setCurrentCell(0, fp.C_TITLE)
    assert p.panel.get_b.text() == "Open" and p.panel.torrent_b.isVisible()
    p.panel.torrent_b.click()
    assert m.added[-1][0] == big.torrent
    p.table.setCurrentCell(1, fp.C_TITLE)
    assert not p.panel.torrent_b.isVisible()


def test_core_only_with_its_key_and_the_sources_dialog(app, settings, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt

    from udp.gui import finder_page as fp
    settings.finder_sources = ["archive", "core"]
    settings.finder_known = []
    p = fp.FinderPage(_M(), settings)
    assert "core" not in settings.finder_sources and "openfolders" not in settings.finder_sources
    assert {"github", "duckduckgo", "sourceforge"} <= set(settings.finder_sources)
    dlg = fp.SourcesDialog(p, settings)
    texts = [dlg.list.item(i).text() for i in range(dlg.list.count())]
    assert any(t.startswith("Personal use") for t in texts)
    core = next(dlg.list.item(i) for i in range(dlg.list.count()) if dlg.list.item(i).data(Qt.UserRole) == "core")
    assert "free key" in core.text()
    core.setCheckState(Qt.Checked)
    assert core.checkState() == Qt.Unchecked and "core" not in settings.finder_sources and "key" in dlg.msg.text()
    # Check sources: one small search; every ticked line says how it went
    res = fd.SearchResult()
    res.keys = {"Internet Archive": "archive", "GitHub Releases": "github"}
    res.timing = {"Internet Archive": 1.2, "GitHub Releases": 0.4}
    res.problems = {"GitHub Releases": "couldn't be reached (ConnectError)"}
    monkeypatch.setattr(fd, "search", lambda *a, **k: res)
    dlg.health_b.click()
    assert wait(app, lambda: "didn't answer" in dlg.msg.text(), 5)
    line = {dlg.list.item(i).data(Qt.UserRole): dlg.list.item(i).text() for i in range(dlg.list.count())}
    assert "✓ answers in 1.2 s" in line["archive"] and "✗ couldn't be reached" in line["github"]
    # the 7-day list: off forgets it
    dlg.cache_on.setChecked(False)
    dlg.peek.setChecked(False)
    dlg.accept()
    assert settings.finder_cache_on is False and settings.finder_check_visible is False


def test_tooltips_stay_short():
    import pathlib
    import re
    src = pathlib.Path(__file__).resolve().parents[1].joinpath("udp", "gui", "finder_page.py").read_text("utf-8")
    for tip in re.findall(r'setToolTip\("([^"{]*)"\)', src):
        assert len(tip) <= 45, tip


@pytest.mark.parametrize("kind,first", [("ebooks", "epub"), ("audio", "mp3"), ("programs", "exe")])
def test_web_file_types(kind, first):
    assert fd.WEB_EXTS[kind][0] == first
