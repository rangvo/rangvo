"""Phase 11: site spider, image dimensions/filters, list import, speed of checks."""
import io
import threading

from PIL import Image

from udp.grabber import fill_sizes, image_dimensions, links_from_file, links_from_list
from udp.spider import SpiderOptions, crawl

from .conftest import Handler


def img(w, h, fmt="PNG"):
    b = io.BytesIO()
    Image.new("RGB", (w, h), (200, 30, 30)).save(b, fmt)
    return b.getvalue()


def test_image_dimensions_from_partial_bytes():
    big = img(1600, 900, "JPEG")
    assert image_dimensions(big[:4096]) == (1600, 900, "JPEG")
    assert image_dimensions(img(32, 32)) == (32, 32, "PNG")
    assert image_dimensions(b'<svg xmlns="x" width="300" height="150"></svg>') == (300, 150, "SVG")


def test_grabbed_images_get_pixel_size(server, settings):
    Handler.static["/imgs/photo.jpg"] = (img(1920, 1080, "JPEG"), "image/jpeg")
    Handler.static["/imgs/icon.png"] = (img(24, 24), "image/png")
    links = links_from_list([f"{server}/imgs/photo.jpg", f"{server}/imgs/icon.png"], server, include_images=True)
    fill_sizes(links, settings)
    dims = {l.name: (l.width, l.height, l.fmt) for l in links}
    assert dims["photo.jpg"] == (1920, 1080, "JPEG") and dims["icon.png"] == (24, 24, "PNG")


def test_import_list_file(tmp_path):
    f = tmp_path / "list.csv"
    f.write_text("name,url\nA,https://x.test/a.jpg\nB,https://x.test/b.pdf\nmagnet:?xt=urn:btih:abc\n")
    got = links_from_file(str(f))
    assert [l.url for l in got] == ["https://x.test/a.jpg", "https://x.test/b.pdf", "magnet:?xt=urn:btih:abc"]


def test_spider_crawls_site_with_depth_types_and_robots(server, settings):
    Handler.static["/robots.txt"] = (b"User-agent: *\nDisallow: /page/site/private/\n", "text/plain")
    Handler.pages["/page/site/"] = ('<a href="/page/site/a.html">A</a> <a href="/page/site/private/p.html">P</a>'
                               '<a href="https://other.example/x.pdf">ext</a><a href="/page/site/r0.pdf">r0</a>')
    Handler.pages["/page/site/a.html"] = '<a href="/page/site/b.html">B</a><a href="/page/site/r1.pdf">r1</a><img src="/page/site/i1.jpg">'
    Handler.pages["/page/site/b.html"] = '<a href="/page/site/c.html">C</a><a href="/page/site/r2.pdf">r2</a>'
    Handler.pages["/page/site/c.html"] = '<a href="/page/site/r3.pdf">r3</a>'
    Handler.pages["/page/site/private/p.html"] = '<a href="/page/site/secret.pdf">s</a>'
    progress = []
    res = crawl(f"{server}/page/site/", settings,
                SpiderOptions(max_depth=2, categories={"Documents"}, delay=0),
                progress=lambda v, f, u: progress.append(v))
    names = sorted(l.url.rsplit("/", 1)[1] for l in res.links)
    # depth 0: r0 (+ external x.pdf is a file link on the page), depth1: r1, depth2: r2; c.html (depth 3) not read
    assert "r0.pdf" in names and "r1.pdf" in names and "r2.pdf" in names
    assert "r3.pdf" not in names and "secret.pdf" not in names          # depth limit, robots.txt
    assert "i1.jpg" not in names                                          # type filter
    assert res.pages_skipped_robots == 1 and progress
    # stop button
    stop = threading.Event()
    stop.set()
    assert crawl(f"{server}/page/site/", settings, SpiderOptions(delay=0), stop_event=stop).pages_visited == 0
