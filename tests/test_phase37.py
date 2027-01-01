"""Phase 37: licences (gallery-dl as a separate program, notices, source package), Scribd's reason, news articles
saved as PDF / EPUB (from the app and from the browser as the reader sees the page), documents inside page data,
"verify you are human" pages."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from tests.conftest import Handler
from udp import article as A

APP = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ licences
def test_gallery_dl_is_never_loaded_into_the_app(settings, server):
    """gallery-dl (GPL-2.0 only) runs as its own program: recognising links and downloading leave the app's
    Python without it."""
    code = ("import sys; from udp.engine import gallery_engine as g; "
            "a = g.is_gallery_url('https://www.deviantart.com/artist/art/name-123'); "
            "b = g.is_gallery_url('https://example.com/page'); v = g.version(); "
            "print(a, b, v != '?', 'gallery_dl' in sys.modules)")
    env = dict(os.environ, UDP_DATA_DIR=os.environ["UDP_DATA_DIR"])
    r = subprocess.run([sys.executable, "-c", code], cwd=APP, capture_output=True, text=True, env=env, timeout=120)
    assert r.stdout.split() == ["True", "False", "True", "False"], r.stderr[-800:]
    pf = Path(os.environ["UDP_DATA_DIR"]) / "gallery-dl" / "patterns.json"
    data = json.loads(pf.read_text())
    assert len(data["patterns"]) > 500 and data["stamp"].startswith("pkg:")
    # the build excludes it from the app and builds it as its own program
    bat = (APP / "build_exe.bat").read_text()
    assert "--exclude-module gallery_dl" in bat and "gallery_runner\\gdl_main.py" in bat
    assert "--collect-all gallery_dl ^\n  --collect-all libtorrent" not in bat
    assert "GPL-2.0-or-later" in (APP / "gallery_runner" / "gdl_main.py").read_text().splitlines()[0]
    assert not any(re.search(r"^\s*(import gallery_dl|from gallery_dl)", p.read_text(encoding="utf-8"), re.M)
                   for p in (APP / "udp").rglob("*.py"))


def test_updated_gallery_dl_is_used_only_while_unchanged(settings, monkeypatch, tmp_path):
    from udp.engine import gallery_engine as g
    monkeypatch.setenv("UDP_GDL_OVERRIDE_TEST", "1")
    wheel = tmp_path / "w.whl"
    with zipfile.ZipFile(wheel, "w") as z:              # a stand-in "newer gallery-dl"
        z.writestr("gallery_dl/__init__.py", "def main():\n    return 0\n")
        z.writestr("gallery_dl/version.py", "__version__ = '9.9.9'\n")
    d = g.override_dir()
    (d / "gallery_dl-9.9.9-py3-none-any.whl").write_bytes(wheel.read_bytes())
    sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
    state = {"version": "9.9.9", "file": "gallery_dl-9.9.9-py3-none-any.whl", "sha256": sha,
             "runner": g._runner_stamp()}
    (d / "state.json").write_text(json.dumps(state))
    g.version.cache_clear()
    assert g.updated_wheel()[1] == "9.9.9" and g.version() == "9.9.9"
    (d / "gallery_dl-9.9.9-py3-none-any.whl").write_bytes(wheel.read_bytes() + b"x")   # changed on disk
    g.version.cache_clear()
    assert g.updated_wheel() == ("", "") and g.version() != "9.9.9"
    (d / "state.json").write_text(json.dumps({**state, "runner": "exe:other-build"}))      # app rebuilt
    assert g.updated_wheel() == ("", "")
    g.version.cache_clear()
    g.reset_patterns()


def test_licence_notices_and_source_package(tmp_path):
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in (APP / "LICENSE").read_text()[:200]
    r = subprocess.run([sys.executable, str(APP / "scripts" / "collect_licenses.py"), str(tmp_path / "lic")],
                       cwd=APP, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-800:]
    notes = (tmp_path / "lic" / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    for must in ("AGPL", "pymupdf", "PySide6", "FFmpeg", "libmpv", "gallery-dl (separate program", "yt-dlp"):
        assert must.lower() in notes.lower(), must
    assert (tmp_path / "lic" / "texts" / "GPL-2.0.txt").exists()
    assert any(p.name.startswith("PySide6-") and (p / "LGPL-3.0.txt").exists()
               for p in (tmp_path / "lic" / "python").iterdir())
    assert any(p.name.startswith("gallery") for p in (tmp_path / "lic" / "programs").iterdir())
    if sys.platform == "win32":                                          # every package has its text
        # (Phase 99: only on Windows – the app's own .venv holds only its pinned packages, which ship their texts;
        # a Linux test machine's system Python brings Ubuntu's packages, many without a licence file)
        assert "no licence file shipped" not in notes
    r = subprocess.run([sys.executable, str(APP / "scripts" / "make_source_zip.py"), str(tmp_path / "src")],
                       cwd=APP, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-800:]
    z = zipfile.ZipFile(next((tmp_path / "src").glob("*-source.zip")))
    names = z.namelist()
    assert "desktop_app/udp/article.py" in names and "desktop_app/LICENSE" in names
    assert "desktop_app/gallery_runner/gdl_main.py" in names
    assert not [n for n in names if n.startswith(("keys/", "Reference/")) or n.endswith((".pem", ".key"))
                or (n.startswith("desktop_app/tests/data/handwriting/") and not n.endswith("README.md"))]
    # 9 Dec 2026 (his decision for the 0.9 Preview release): the source zip holds what GitHub has – never the
    # private files or the development notes, and nothing from outside desktop_app
    assert all(n.startswith("desktop_app/") for n in names)
    for private in ("desktop_app/tests/private_words.txt", "desktop_app/udp/finder_personal.py",
                    "desktop_app/PHASES.md", "desktop_app/ARCHITECTURE.md", "desktop_app/MODULES.md",
                    "desktop_app/PROMPTS.md"):
        assert private not in names, private
    if (APP.parent / "publish" / "public" / "README.md").is_file():
        assert "desktop_app/README.md" in names                        # (the public README)


# ------------------------------------------------------------------ Scribd and "verify you are human" pages
def test_scribd_says_why(settings, tmp_path):
    from udp.db import Database
    from udp.grabber import GrabError, grab_page
    from udp.manager import DownloadManager
    from udp.site_rules import closed_reason
    assert closed_reason("https://www.scribd.com/document/412345678/Some-Notes")
    assert closed_reason("https://www.scribd.com/doc/1234/x") and closed_reason("https://www.everand.com/book/1/x")
    assert not closed_reason("https://www.scribd.com/") and not closed_reason("https://dl.scribdassets.com/a.pdf")
    with pytest.raises(GrabError, match="Scribd subscribers"):
        grab_page("https://www.scribd.com/document/412345678/Some-Notes", settings)
    m = DownloadManager(settings, Database(tmp_path / "s.db"))
    try:
        it = m.add("https://www.scribd.com/document/412345678/Some-Notes")
        end = time.time() + 20
        while it.status not in ("failed", "completed") and time.time() < end:
            time.sleep(0.1)
        assert it.status == "failed" and "Scribd subscribers" in it.error and "Find Files" in it.error
    finally:
        m.shutdown()


def test_human_check_pages_and_documents_inside_page_data(settings, server):
    from udp.grabber import GrabError, grab_page, links_from_html
    wall = ("<html><head><title>Just a moment...</title></head><body><div id='cf'>Checking your browser"
            "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/jsch/v1'></script></div></body></html>")
    assert A.is_bot_wall(wall) and not A.is_bot_wall("<html><head><title>News</title></head><body>hi</body></html>")
    Handler.pages["/page/wall"] = wall
    with pytest.raises(GrabError, match="verify you are human"):
        grab_page(f"{server}/page/wall", settings)
    with pytest.raises(A.ArticleError, match="verify you are human"):
        A.fetch(f"{server}/page/wall", settings)
    html = ('<script>var e={"pages":[{"pdf":"https:\\/\\/cdn.example.com\\/ep\\/p1.pdf"},'
            '{"pdf":"/ep/2026/p2.pdf?v=3"}],"pic":"/a/b.jpg"}</script>')
    urls = {l.url for l in links_from_html(html, "https://news.example.com/epaper/today")}
    assert {"https://cdn.example.com/ep/p1.pdf", "https://news.example.com/ep/2026/p2.pdf?v=3"} <= urls
    assert not any(u.endswith(".jpg") for u in urls)


# ------------------------------------------------------------------ articles
BN = ("কলকাতা ও সংলগ্ন এলাকায় আগামী ৪৮ ঘণ্টায় ভারী বৃষ্টির সম্ভাবনা রয়েছে বলে জানিয়েছে আবহাওয়া দফতর। "
      "উপকূলবর্তী জেলাগুলিতে সতর্কতা জারি করা হয়েছে।")
EN = ("The weather office said a low-pressure area over the Bay of Bengal is likely to intensify over the next two "
      "days, bringing heavy rain to several districts, and asked people to follow official advice.")


def news_page(paywall="selector", locked_text="SUBSCRIBER ONLY"):
    ld = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": "Heavy rain likely in Kolkata",
          "author": [{"@type": "Person", "name": "Staff Reporter"}], "datePublished": "2026-10-20T08:30:00+05:30"}
    locked = ""
    if paywall == "selector":
        ld.update(isAccessibleForFree="False", hasPart={"@type": "WebPageElement", "isAccessibleForFree": "False",
                                                         "cssSelector": ".paywall"})
        locked = '<div class="paywall">' + "".join(f"<p>{locked_text} {EN}</p>" for _ in range(3)) + "</div>"
    elif paywall == "whole":
        ld.update(isAccessibleForFree=False)
    return f"""<!doctype html><html><head><title>Heavy rain likely in Kolkata | Daily Sample</title>
<meta property="og:title" content="Heavy rain likely in Kolkata"><meta property="og:site_name" content="Daily Sample">
<script type="application/ld+json">{json.dumps(ld)}</script><script>var tracking = 1;</script></head><body>
<header><nav><a href="/">Home</a> <a href="/politics">Politics</a> <a href="/sports">Sports</a></nav></header>
<div class="ad">Advertisement – buy now</div>
<main><article><h1>Heavy rain likely in Kolkata</h1><p class="byline">By Staff Reporter</p>
<figure><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" data-src="/art/storm.png" alt="storm">
<figcaption>Clouds over the Hooghly</figcaption></figure>
{''.join(f'<p>{BN}</p>' for _ in range(2))}{''.join(f'<p>{EN}</p>' for _ in range(3))}
<img src="/art/pixel.png" width="1" height="1">{locked}</article></main>
<aside><h3>Most read</h3><ul><li><a href="/a">Other story one</a></li></ul></aside>
<footer>© Daily Sample · <a href="/privacy">Privacy</a></footer></body></html>"""


@pytest.fixture
def news(server):
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (900, 500), (40, 90, 160)).save(buf, "PNG")
    Handler.static["/art/storm.png"] = (buf.getvalue(), "image/png")
    Handler.static["/art/pixel.png"] = (buf.getvalue()[:60], "image/png")
    Handler.pages["/page/news-free"] = news_page(None)
    Handler.pages["/page/news-locked"] = news_page("selector")
    Handler.pages["/page/news-whole"] = news_page("whole")
    Handler.pages["/page/headlines"] = "<html><body>" + "".join(f"<a href='/n{i}'>Story {i}</a>" for i in range(30)) \
        + "</body></html>"
    return server


def test_article_from_the_app(settings, news, tmp_path):
    import pymupdf
    a = A.fetch(f"{news}/page/news-free", settings)
    assert a.title == "Heavy rain likely in Kolkata" and a.byline == "Staff Reporter" and a.site == "Daily Sample"
    assert a.published == "20 Oct 2026" and a.words > 100 and not a.held_back
    for junk in ("Advertisement", "Most read", "Privacy", "Politics", "tracking"):
        assert junk not in a.html, junk
    assert f"{news}/art/storm.png" in a.html and "data:image" not in a.html and "pixel" not in a.html
    assert "By Staff Reporter" not in a.html and "<h1>" not in a.html          # (printed once, above)
    pdf = A.save(a, str(tmp_path), "pdf", settings)
    doc = pymupdf.open(pdf)
    assert doc.metadata["title"] == a.title and len(doc[0].get_images()) == 1
    text = "".join(p.get_text() for p in doc)
    assert "Heavy rain likely in Kolkata" in text and "Saved" in text and "low-pressure" in text
    epub = A.save(a, str(tmp_path), "epub", settings)
    z = zipfile.ZipFile(epub)
    assert z.namelist()[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
    body = z.read("OEBPS/article.xhtml").decode()
    assert BN[:20] in body and 'lang="bn"' in body and "images/img00.jpg" in body
    import lxml.etree as et
    et.fromstring(z.read("OEBPS/article.xhtml"))                              # well-formed XHTML
    assert pymupdf.open(epub).page_count >= 1
    assert os.path.basename(A.save(a, str(tmp_path), "pdf", settings)) == "Heavy rain likely in Kolkata (1).pdf"


def test_article_subscriber_parts_are_not_taken_by_the_app(settings, news):
    a = A.fetch(f"{news}/page/news-locked", settings)
    assert "SUBSCRIBER ONLY" not in a.html and a.held_back and "extension" in a.held_back
    with pytest.raises(A.ArticleError, match="subscribers"):
        A.fetch(f"{news}/page/news-whole", settings)
    with pytest.raises(A.ArticleError, match="No article text"):
        A.fetch(f"{news}/page/headlines", settings)
    # the page as a subscriber's browser shows it: everything they can read is kept
    seen = A.from_html(news_page("selector"), f"{news}/page/news-locked", as_seen=True)
    assert seen.html.count("SUBSCRIBER ONLY") == 3 and not seen.held_back
    assert not A._public_host("127.0.0.1") and not A._public_host("192.168.1.10")


def test_page_as_seen_in_a_real_browser(news):
    """The extension's pageAsSeen(), run in Chromium: what the page hides from the reader isn't sent."""
    pw = pytest.importorskip("playwright.sync_api")
    src = (APP / "browser_extension" / "background.js").read_text()
    fn = re.search(r"function pageAsSeen\(maxBytes\) \{.*?\n\}\n", src, re.S).group(0)
    base = news_page(None)
    hidden = "".join(f"<p>HIDDEN-PART {i} {EN}</p>" for i in range(5))
    Handler.pages["/page/v-none"] = base.replace("</article>", f'<div style="display:none">{hidden}</div></article>')
    Handler.pages["/page/v-blur"] = base.replace("</article>", f'<div style="filter:blur(6px)">{hidden}</div></article>')
    Handler.pages["/page/v-clip"] = base.replace("<article>", '<article style="max-height:260px;overflow:hidden">') \
        .replace("</article>", f"{hidden}</article>")
    Handler.pages["/page/v-all"] = base.replace("</article>", f"<div>{hidden}</div></article>")
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no Chromium for Playwright here: {str(e)[:80]}")
        page = b.new_page()
        got = {}
        for n in ("v-none", "v-blur", "v-clip", "v-all"):
            page.goto(f"{news}/page/{n}")
            got[n] = page.evaluate(f"({fn})(900000)")
        small = page.evaluate(f"({fn})(3000)")
        b.close()
    assert [got[n]["html"].count("HIDDEN-PART") for n in ("v-none", "v-blur", "v-clip", "v-all")] == [0, 0, 0, 5]
    assert "tracking" not in got["v-all"]["html"] and "ld+json" in got["v-all"]["html"]
    assert small["truncated"] and len(small["html"]) < 3000
    a = A.from_html(got["v-all"]["html"], f"{news}/page/v-all", as_seen=True)
    assert a.html.count("HIDDEN-PART") == 5 and a.title == "Heavy rain likely in Kolkata"


def test_article_entries_in_the_download_list(settings, news, tmp_path):
    from udp.db import Database
    from udp.manager import DownloadManager
    from udp.server import LocalServer
    m = DownloadManager(settings, Database(tmp_path / "a.db"))
    try:
        api = LocalServer(0, manager=m, settings=settings)
        r = api.handle({"cmd": "article", "url": f"{news}/page/news-locked", "html": news_page("selector"),
                        "format": "epub"})
        assert r.get("ok"), r
        it = m.items[r["id"]]
        snap = it.snapshot
        assert os.path.exists(snap)
        end = time.time() + 60
        while it.status not in ("completed", "failed") and time.time() < end:
            time.sleep(0.1)
        assert it.status == "completed", it.error
        assert it.filename.endswith(".epub") and it.category == "eBooks" and os.path.exists(it.path)
        assert not os.path.exists(snap) and it.snapshot == ""                 # (the page isn't kept)
        assert b"SUBSCRIBER ONLY" in zipfile.ZipFile(it.path).read("OEBPS/article.xhtml")   # as the reader saw it
        assert api.handle({"cmd": "article", "url": "javascript:alert(1)", "html": "x"}).get("error")
        # a link that turned out to be a web page → "Save as article"
        bad = m.add(f"{news}/page/news-free")
        end = time.time() + 60
        while bad.status not in ("completed", "failed") and time.time() < end:
            time.sleep(0.1)
        assert bad.status == "failed" and "Save as article" in bad.error
        assert m.save_as_article(bad.id, "pdf")
        end = time.time() + 60
        while bad.status not in ("completed", "failed") and time.time() < end:
            time.sleep(0.1)
        assert bad.status == "completed" and bad.kind == "article" and bad.filename.endswith(".pdf"), bad.error
        assert bad.category == "Documents" and os.path.getsize(bad.path) > 1000
    finally:
        m.shutdown()


def test_screens_offer_articles_and_gallery_dl_update(settings, news, tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from udp.db import Database
    from udp.gui import theme
    from udp.gui.add_dialog import AddDialog
    from udp.gui.settings_dialog import SettingsDialog
    from udp.manager import DownloadManager
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    m = DownloadManager(settings, Database(tmp_path / "g.db"), autostart_loop=False)
    try:
        dlg = AddDialog(m, settings, f"{news}/page/news-free\n{news}/files/report.pdf", {})
        dlg._detect()
        assert not dlg.article_fmt.isEnabled()
        dlg.article.setChecked(True)
        assert dlg.article_fmt.isEnabled() and "web page" in dlg.detect_label.text()
        dlg.article_fmt.setCurrentIndex(dlg.article_fmt.findData("epub"))
        dlg._accept(False)
        kinds = {i.url: (i.kind, i.article_format, i.category) for i in m.items.values()}
        assert kinds[f"{news}/page/news-free"] == ("article", "epub", "eBooks")
        assert kinds[f"{news}/files/report.pdf"][0] == "http"                 # a file stays a file
        sd = SettingsDialog(settings)
        assert sd.art_fmt.currentData() == "pdf" and not hasattr(sd, "gdv")      # (106.1: gallery-dl in Features)
        sd.art_fmt.setCurrentIndex(sd.art_fmt.findData("epub"))
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Ok)
        sd._save()
        assert sd.result_settings().article_format == "epub"
    finally:
        m.shutdown()
