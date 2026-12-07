import threading
import time
from pathlib import Path

import pytest

from udp.engine.http_engine import DownloadError, DownloadStopped, HttpDownloader
from udp.engine.ratelimit import TokenBucket
from udp.models import DownloadItem
from udp.utils import choose_filename, parse_content_disposition, sanitize_filename

from .conftest import Handler, data_for, sha

MB = 1024 * 1024


def run(item, settings, **kw):
    return HttpDownloader(item, settings, **kw).run()


def test_segmented_download_is_byte_exact(server, settings):
    size = 9 * MB + 123
    item = DownloadItem(url=f"{server}/files/big.bin?size={size}")
    path = run(item, settings)
    assert Path(path).name == "big.bin"
    assert sha(Path(path).read_bytes()) == sha(data_for(size))
    assert item.resumable and item.size == size and item.downloaded == size
    ranges = [r for r in Handler.requests if r["path"] == "/files/big.bin" and r["range"]]
    assert len(ranges) >= 8   # probe + 8 segments (+ stolen halves)
    assert not Path(path + ".udpart").exists()
    assert Path(path).parent.name == "Other"   # category folder


def test_no_range_server_falls_back_to_single_stream(server, settings):
    size = 3 * MB
    item = DownloadItem(url=f"{server}/files/norange.zip?size={size}&range=0")
    path = run(item, settings)
    assert not item.resumable
    assert sha(Path(path).read_bytes()) == sha(data_for(size))
    assert Path(path).parent.name == "Compressed"


def test_retries_after_connection_drops(server, settings):
    size = 4 * MB
    item = DownloadItem(url=f"{server}/files/flaky.bin?size={size}&drop_after=300000&drops=6&key=flaky")
    path = run(item, settings)
    assert sha(Path(path).read_bytes()) == sha(data_for(size))


def test_non_resumable_drop_restarts_from_zero(server, settings):
    size = 2 * MB
    item = DownloadItem(url=f"{server}/files/flaky2.bin?size={size}&range=0&drop_after=500000&drops=2&key=flaky2")
    path = run(item, settings)
    assert sha(Path(path).read_bytes()) == sha(data_for(size))


def test_pause_and_resume_continues_where_it_stopped(server, settings):
    size = 6 * MB
    url = f"{server}/files/pause.bin?size={size}&delay=0.01"
    item = DownloadItem(url=url)
    stop = threading.Event()
    dl = HttpDownloader(item, settings, stop_event=stop)
    t = threading.Thread(target=lambda: pytest.raises(DownloadStopped, dl.run))
    t.start()
    while item.downloaded < 1 * MB:
        time.sleep(0.02)
    stop.set()
    t.join(10)
    done_before = item.downloaded
    assert 0 < done_before < size
    assert Path(item.part_path).exists()
    # simulate app restart: item round-trips through dict (DB)
    item2 = DownloadItem.from_dict(item.to_dict())
    Handler.requests.clear()
    path = run(item2, settings)
    assert sha(Path(path).read_bytes()) == sha(data_for(size))
    # the resumed run must not re-request bytes 0.. of the first segment
    starts = [int(r["range"].split("=")[1].split("-")[0]) for r in Handler.requests
              if r["path"] == "/files/pause.bin" and r["range"] and r["range"] != "bytes=0-0"]
    assert min(starts) > 0


def test_content_disposition_and_redirect_names(server, settings):
    cd = "attachment; filename*=UTF-8''My%20Report%20%E2%9C%93.pdf"
    item = DownloadItem(url=f"{server}/download.php?id=5&size=2000&cd={cd.replace('%', '%25').replace(' ', '%20').replace(';', '%3B')}")
    path = run(item, settings)
    assert Path(path).name == "My Report ✓.pdf"
    assert Path(path).parent.name == "Documents"
    item = DownloadItem(url=f"{server}/redirect?to=/cdn/real-name.mp4%3Fsize%3D5000")
    path = run(item, settings)
    assert Path(path).name == "real-name.mp4"


def test_unknown_size_chunked_stream(server, settings):
    size = 1500000
    item = DownloadItem(url=f"{server}/files/stream.bin?size={size}&chunked=1&range=0")
    path = run(item, settings)
    assert item.size == size
    assert sha(Path(path).read_bytes()) == sha(data_for(size))


def test_empty_file(server, settings):
    item = DownloadItem(url=f"{server}/files/empty.txt?size=0")
    path = run(item, settings)
    assert Path(path).stat().st_size == 0


def test_http_errors_fail_fast_with_hint(server, settings):
    with pytest.raises(DownloadError, match="404"):
        run(DownloadItem(url=f"{server}/status/404"), settings)
    with pytest.raises(DownloadError, match="expired"):
        run(DownloadItem(url=f"{server}/status/410"), settings)


def test_cookies_and_referer_are_sent(server, settings):
    item = DownloadItem(url=f"{server}/needcookie/f.bin?size=5000", cookies="session=abc",
                        referer="https://example.com/page")
    path = run(item, settings)
    assert Path(path).stat().st_size == 5000
    req = [r for r in Handler.requests if r["path"] == "/needcookie/f.bin"][-1]
    assert req["referer"] == "https://example.com/page"


def test_existing_file_is_not_overwritten(server, settings):
    p1 = run(DownloadItem(url=f"{server}/files/same.bin?size=1000"), settings)
    p2 = run(DownloadItem(url=f"{server}/files/same.bin?size=1000"), settings)
    assert Path(p1).name == "same.bin" and Path(p2).name == "same (1).bin"


def test_speed_limit(server, settings):
    size = 600 * 1024
    limiter = TokenBucket(300 * 1024)   # 300 KB/s
    t0 = time.monotonic()
    run(DownloadItem(url=f"{server}/files/slow.bin?size={size}"), settings, global_limiter=limiter)
    took = time.monotonic() - t0
    assert 1.3 < took < 4.0, took


def test_filename_helpers():
    assert sanitize_filename('a<b>c:"d|e?.txt') == "a_b_c__d_e_.txt"
    assert sanitize_filename("CON.txt") == "_CON.txt"
    assert sanitize_filename("  ...  ") == "download"
    assert parse_content_disposition('attachment; filename="x y.zip"') == "x y.zip"
    assert parse_content_disposition("inline; filename=abc.pdf") == "abc.pdf"
    assert choose_filename("https://h/dl?id=1", None, "application/pdf") == "dl.pdf"
    assert len(sanitize_filename("a" * 400 + ".mp4")) <= 180


def test_drops_really_happened():
    # the flaky tests above must have consumed all their planned connection drops
    assert Handler.drops.get("flaky") == 0
    assert Handler.drops.get("flaky2") == 0
