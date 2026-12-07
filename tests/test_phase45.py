"""Phase 45 – robustness: crash-safe converter output, the app's own leftovers cleaned up, downloads that are really
a web page (or a disguised program) caught, and the Updates & health panel. Real FFmpeg conversions, real downloads
from the local test server, real files in real folders."""
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from udp import content_check as cc
from udp import health
from udp.converter import PART_TAG, ConverterQueue, ConvertJob, JobCanceled, part_name, run_job
from udp.db import Database
from udp.manager import DownloadManager
from udp.models import DownloadItem, Kind, Status
from udp.postprocess import ChecksumError
from udp.tools import ffmpeg_exe

from .conftest import Handler

OLD = time.time() - 5 * 3600


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def wait_for(cond, timeout=30.0, app=None):
    end = time.time() + timeout
    while time.time() < end:
        if app is not None:
            app.processEvents()
        if cond():
            return True
        time.sleep(0.03)
    return False


def _age(path, t=OLD):
    os.utime(path, (t, t))


# ------------------------------------------------------------------ converter: never a half-written output
def test_part_name():
    assert part_name(r"C:\v\clip.mp4") == r"C:\v\clip" + PART_TAG + ".mp4"
    assert part_name("/x/a.b.mkv").endswith("a.b.udp-part.mkv")


def test_output_appears_only_when_complete(settings, sample_video, tmp_path):
    src = tmp_path / "clip.mp4"
    shutil.copy(sample_video, src)
    settings.use_gpu = False
    seen = []
    job = ConvertJob([str(src)], "convert", "webm")

    def prog(_p):
        if job.output:
            seen.append((os.path.exists(job.output), os.path.exists(part_name(job.output))))
    out = run_job(job, settings, on_progress=prog)
    assert os.path.getsize(out) > 0 and not os.path.exists(part_name(out))
    working = [final for final, work in seen if work]
    assert working and not any(working)                     # the real name never existed while it worked
    assert not any(work for final, work in seen if final)   # (only the "done" report after the rename sees it)


def test_cancel_and_failure_leave_nothing(settings, tmp_path):
    src = tmp_path / "long.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)],
                   check=True)
    settings.use_gpu = False
    stop = threading.Event()
    job = ConvertJob([str(src)], "convert", "webm")
    threading.Timer(1.5, stop.set).start()
    with pytest.raises(JobCanceled):
        run_job(job, settings, stop)
    assert not os.path.exists(job.output) and not os.path.exists(part_name(job.output))
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(b"\x00" * 5000)                         # not a video: FFmpeg fails
    job2 = ConvertJob([str(bad)], "convert", "mp4_h264")
    with pytest.raises(Exception):
        run_job(job2, settings)
    assert not job2.output or (not os.path.exists(job2.output) and not os.path.exists(part_name(job2.output)))


def test_removing_a_job_removes_its_crash_fragment(settings, tmp_path):
    q = ConverterQueue(settings, Database(tmp_path / "c.db"))
    try:
        out = tmp_path / "movie_converted.mp4"
        job = ConvertJob([str(tmp_path / "gone.mp4")], "convert")
        job.status, job.output = "failed", str(out)
        frag = Path(part_name(str(out)))
        frag.write_bytes(b"half")
        with q.lock:
            q.jobs[job.id] = job
        q.remove(job.id)
        assert not frag.exists()
    finally:
        q.shutdown()


# ------------------------------------------------------------------ leftovers
def test_stale_temp_finds_only_old_app_items(tmp_path):
    t = tmp_path / "temp"
    t.mkdir()
    old_dir = t / "udp_ff_abc"
    old_dir.mkdir()
    (old_dir / "log.txt").write_text("x" * 100)
    _age(old_dir / "log.txt")
    _age(old_dir)
    cookies = t / "udp_cookies_123.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n.site\tTRUE\t/\tFALSE\t0\tsid\tsecret\n")
    _age(cookies)
    young = t / "udp_ocr_new"
    young.mkdir()
    other = t / "firefox_tmp.bin"
    other.write_bytes(b"1")
    _age(other)
    found = {os.path.basename(lo.path): lo for lo in health.stale_temp(2, str(t))}
    assert set(found) == {"udp_ff_abc", "udp_cookies_123.txt"}
    assert found["udp_ff_abc"].size == 100 and found["udp_ff_abc"].age_h > 4
    n, freed, problems = health.remove(list(found.values()), str(t))
    assert n == 2 and freed > 100 and not problems
    assert not old_dir.exists() and not cookies.exists() and young.exists() and other.exists()


def test_recent_activity_inside_a_folder_keeps_it(tmp_path):
    d = tmp_path / "udp_job_busy"
    d.mkdir()
    (d / "page.png").write_bytes(b"1")           # written just now
    _age(d)
    assert health.stale_temp(2, str(tmp_path)) == []


def test_remove_rechecks_every_path(tmp_path):
    t = tmp_path / "temp"
    t.mkdir()
    keep = tmp_path / "udp_outside.txt"           # right name, wrong folder
    keep.write_text("mine")
    doc = t / "report.docx"                       # right folder, not the app's
    doc.write_text("mine")
    video = tmp_path / "holiday.mp4"              # "converter" leftover that isn't a fragment
    video.write_bytes(b"v")
    forged = [health.Leftover(str(keep), 4, "temp"), health.Leftover(str(doc), 4, "temp"),
              health.Leftover(str(video), 1, "converter"), health.Leftover(str(video), 1, "other")]
    assert health.remove(forged, str(t)) == (0, 0, [])
    assert keep.exists() and doc.exists() and video.exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_links_are_never_followed(tmp_path):
    t = tmp_path / "temp"
    t.mkdir()
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "photo.jpg").write_bytes(b"p" * 50)
    try:
        os.symlink(precious, t / "udp_link", target_is_directory=True)
    except OSError:
        pytest.skip("can't make links here")
    _age(t / "udp_link")
    assert health.stale_temp(0, str(t)) == []
    assert health.remove([health.Leftover(str(t / "udp_link"), 0, "temp")], str(t))[0] == 0
    assert (precious / "photo.jpg").exists()


def test_converter_fragments_from_jobs_and_folders(tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    a = out_dir / f"a{PART_TAG}.mp4"
    a.write_bytes(b"a" * 10)
    b = tmp_path / f"b{PART_TAG}.mkv"
    b.write_bytes(b"b")
    run = tmp_path / f"running{PART_TAG}.mp4"
    run.write_bytes(b"r")
    (out_dir / "finished.mp4").write_bytes(b"f")
    jobs = [type("J", (), {"status": "failed", "output": str(tmp_path / "b.mkv")})(),
            type("J", (), {"status": "running", "output": str(tmp_path / "running.mp4")})()]
    found = health.converter_fragments(jobs, [str(out_dir), str(out_dir)])
    assert sorted(os.path.basename(lo.path) for lo in found) == sorted([a.name, b.name])
    assert health.remove(found)[0] == 2 and run.exists() and (out_dir / "finished.mp4").exists()


def test_startup_sweep_never_raises(monkeypatch):
    monkeypatch.setattr(health, "stale_temp", lambda *a, **k: 1 / 0)
    assert health.startup_sweep() == (0, 0)


def test_find_leftovers_skips_this_session(tmp_path, monkeypatch):
    monkeypatch.setattr(health.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(health, "SESSION_START", time.time() - 10 * 3600)   # the app has run for 10 hours
    early = tmp_path / "udp_cd_from_before"
    early.mkdir()
    _age(early, time.time() - 12 * 3600)
    this_session = tmp_path / "udp_cd_playing"     # ripped 5 h ago, still in the playlist
    this_session.mkdir()
    _age(this_session)
    names = [os.path.basename(lo.path) for lo in health.find_leftovers()]
    assert names == ["udp_cd_from_before"]


def test_storage_and_components(settings):
    from udp import paths
    (paths.data_dir() / "covers").mkdir(parents=True, exist_ok=True)
    (paths.data_dir() / "covers" / "c.jpg").write_bytes(b"x" * 3000)
    rows = health.storage()
    assert ("Book covers", str(paths.data_dir() / "covers"), 3000) in rows
    assert rows[-1][2] <= rows[0][2]
    comps = health.components()
    from udp import __version__
    assert comps[0].name == "Rangvo" and comps[0].version == __version__     # (the name since Phase 77)
    names = [c.name for c in comps]
    assert {"yt-dlp", "FFmpeg", "Calibre", "Windows Defender"} <= set(names)
    ff = next(c for c in comps if c.name == "FFmpeg")
    assert ff.ok and ff.version[:1].isalnum()
    assert health.human(0) == "0 bytes" and health.human(1536) == "1.5 KB"


# ------------------------------------------------------------------ is the download what it says?
PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\n"
HTML = b"<!DOCTYPE html><html><head><title>Sign in</title></head><body>Please log in</body></html>"
EXE = b"MZ\x90\x00" + b"\x00" * 200 + b"This program cannot be run in DOS mode"


def _item(tmp_path, name, data, kind=Kind.HTTP.value):
    p = tmp_path / name
    p.write_bytes(data)
    return DownloadItem(url="https://example.org/" + name, kind=kind, filename=name, save_dir=str(tmp_path)), str(p)


def test_inspect_verdicts(tmp_path):
    for name, data, want in [("a.pdf", PDF, "ok"), ("b.pdf", HTML, "web page"), ("c.jpg", EXE, "disguised"),
                             ("setup.exe", EXE, "ok"), ("setup2.exe", HTML, "web page"), ("page.html", HTML, "ok"),
                             ("notes.txt", EXE, "ok"), ("odd.pdf", b"garbage" * 10, "ok"), ("e.pdf", b"", "ok"),
                             ("tool.zip", EXE, "ok")]:
        p = tmp_path / name
        p.write_bytes(data)
        assert cc.inspect(str(p))[0] == want, name


def test_web_page_fails_and_is_kept_as_html(tmp_path, settings):
    item, path = _item(tmp_path, "paper.pdf", HTML)
    with pytest.raises(ChecksumError) as e:
        cc.content_postprocessor(item, path, settings)
    assert "web page" in str(e.value) and "paper (web page).html" in str(e.value)
    assert not os.path.exists(path) and (tmp_path / "paper (web page).html").read_bytes() == HTML
    assert item.filename == "paper (web page).html"


def test_disguised_program_is_blocked(tmp_path, settings):
    item, path = _item(tmp_path, "invoice.pdf", EXE)
    with pytest.raises(cc.ContentError) as e:
        cc.content_postprocessor(item, path, settings)
    assert "Windows program" in str(e.value)
    assert (tmp_path / "invoice.pdf.blocked").exists() and not os.path.exists(path)
    assert item.filename == "invoice.pdf.blocked"


def test_left_alone_when_off_or_not_a_direct_link(tmp_path, settings):
    item, path = _item(tmp_path, "x.pdf", HTML, kind=Kind.MEDIA.value)
    cc.content_postprocessor(item, path, settings)
    settings.check_download_content = False
    item2, path2 = _item(tmp_path, "y.pdf", HTML)
    cc.content_postprocessor(item2, path2, settings)
    assert os.path.exists(path) and os.path.exists(path2)
    item3, path3 = _item(tmp_path, "z.pdf", PDF)
    settings.check_download_content = True
    cc.content_postprocessor(item3, path3, settings)
    assert os.path.exists(path3) and item3.filename == "z.pdf"


def test_real_downloads_through_the_manager(server, settings, tmp_path):
    Handler.static["/p45/report.pdf"] = (HTML, "application/pdf")
    Handler.static["/p45/photo.jpg"] = (EXE, "image/jpeg")
    Handler.static["/p45/real.pdf"] = (PDF * 50, "application/pdf")
    m = DownloadManager(settings, Database(tmp_path / "d.db"))
    m.postprocessors.insert(0, cc.content_postprocessor)
    try:
        page = m.add(f"{server}/p45/report.pdf")
        prog = m.add(f"{server}/p45/photo.jpg")
        good = m.add(f"{server}/p45/real.pdf")
        done = (Status.COMPLETED.value, Status.FAILED.value)
        assert wait_for(lambda: all(i.status in done for i in (page, prog, good)), 30)
        assert good.status == Status.COMPLETED.value and Path(good.path).read_bytes() == PDF * 50
        assert page.status == Status.FAILED.value and "web page" in page.error
        assert (Path(page.save_dir) / "report (web page).html").exists()
        assert prog.status == Status.FAILED.value and "Blocked" in prog.error
        assert (Path(prog.save_dir) / "photo.jpg.blocked").exists()
        assert not (Path(prog.save_dir) / "photo.jpg").exists()
    finally:
        m.shutdown()


# ------------------------------------------------------------------ the Updates & health panel
def test_health_panel_in_settings(app, settings, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QWidget
    from udp.gui.settings_dialog import SettingsDialog
    q = ConverterQueue(settings, Database(tmp_path / "c.db"))
    try:
        out = tmp_path / "out"
        out.mkdir()
        job = ConvertJob([str(tmp_path / "x.mp4")], "convert")
        job.status, job.output = "failed", str(out / "x_converted.mp4")
        with q.lock:
            q.jobs[job.id] = job
        frag = Path(part_name(job.output))
        frag.write_bytes(b"z" * 2048)
        parent = QWidget()
        parent.conv = q
        monkeypatch.setattr(health, "components", lambda: [health.Component("Universal Downloader Pro", "9", True),
                                                           health.Component("Calibre", "not installed", False,
                                                                            "optional", True)])
        monkeypatch.setattr(health, "stale_temp", lambda *a, **k: [])
        dlg = SettingsDialog(settings, parent)
        names = [dlg.sections.tabText(i) for i in range(dlg.sections.count())]
        assert "Updates & health" in names
        page = dlg.health
        assert page.converter is q
        dlg.sections.setCurrentIndex(names.index("Updates & health"))
        dlg.show()
        assert wait_for(lambda: page.comp.topLevelItemCount() == 2 and page.store.topLevelItemCount() >= 1,
                        20, app)
        assert page.comp.topLevelItem(1).text(0) == "Calibre"
        page.find_leftovers()
        assert wait_for(lambda: page.clean_b.isEnabled(), 20, app)
        assert page.left.topLevelItemCount() == 1 and "2.0 KB" in page.left_msg.text()
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
        page.clean_up()
        assert wait_for(lambda: "Removed 1" in page.left_msg.text(), 20, app)
        assert not frag.exists()
        dlg.close()
        settings2 = settings
        dlg2 = SettingsDialog(settings2)
        dlg2.content_chk.setChecked(False)
        dlg2._save()
        assert dlg2.s.check_download_content is False
    finally:
        q.shutdown()
