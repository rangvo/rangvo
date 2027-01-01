"""Phase 132 – no known failures, and what Phase 137 left open in the Editor (card: PHASE132_CARD.md)."""
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from udp import converter, crash, mpv_setup, vcomp, vhelper
from udp import vedit as ve
from udp.converter import ConvertJob, preview_frame, probe_media, run_job


from .test_phase85 import SPEECH, _until, _write, qapp_85  # noqa: F401  (the Phase 85 Qt app and clip writer)

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ 1: a % sign in the text on a video
def _ink(png: bytes) -> np.ndarray:
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)
    return (a.min(axis=2) > 235)


def test_a_percent_sign_in_the_text_on_a_video_is_written_as_typed(settings, tmp_path):
    from udp.tools import ffmpeg_exe
    src = tmp_path / "grey.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=640x360:d=1:r=25",
                    "-pix_fmt", "yuv420p", str(src)], check=True)
    wide = {}
    for text in ("50", "50% off!", "%{pts} 100%", "it's 5:30 \\ [ok], 50%"):
        opts = {"wm_text": text, "wm_pos": "top-left", "wm_opacity": 1.0, "wm_size": 40}
        cols = np.where(_ink(preview_frame(str(src), opts, at=0.2)).any(axis=0))[0]
        wide[text] = int(cols.max() - cols.min())
        settings.use_gpu = False
        out = run_job(ConvertJob([str(src)], "edit", "", dict(opts)), settings)       # (it failed with FFmpeg 8)
        assert probe_media(out).duration > 0.5
    assert wide["50% off!"] > 2.5 * wide["50"]                     # (FFmpeg 6 left out all after the % instead)
    assert wide["%{pts} 100%"] > 3 * wide["50"]                    # (no code: written as typed)


def test_a_failed_ffmpeg_job_names_the_cause_not_the_aftermath():
    err = ["[Parsed_drawtext_4 @ 0x1] Stray % near ' off!'\n",
           "[vf#0:0 @ 0x1] Error while filtering: Invalid argument\n",
           "[vf#0:0 @ 0x1] Task finished with error code: -22 (Invalid argument)\n",
           "[vost#0:0/libx264 @ 0x2] Terminating thread with return code -22 (Invalid argument)\n",
           "[out#0/mp4 @ 0x3] Nothing was written into output file, because at least one of its streams received no "
           "packets.\n", "frame=    0 fps=0.0 q=0.0 Lsize=       0KiB time=N/A bitrate=N/A speed=N/A\n",
           "[aac @ 0x4] Qavg: nan\n", "Conversion failed!\n"]
    why = converter.ffmpeg_reason(err)
    assert why.startswith("[Parsed_drawtext_4") and "Conversion failed" not in why
    assert converter.ffmpeg_reason(["Conversion failed!\n"]) == "Conversion failed!"       # (nothing else said)
    assert converter.ffmpeg_reason([]) == ""


# ------------------------------------------------------------------ 2: the crash notes never end the app themselves
@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    yield tmp_path
    crash.clean_exit()


def _child(code: str, data) -> subprocess.CompletedProcess:
    head = f"import sys, os, time, threading; sys.path.insert(0, {str(ROOT)!r}); from udp import crash; crash.start()\n"
    return subprocess.run([sys.executable, "-c", head + code], capture_output=True, text=True, timeout=120,
                          env=dict(os.environ, UDP_DATA_DIR=str(data / "data")))


THREADS = """
stop = time.time() + 4
def rec(n): return [rec(n - 1)] if n else 0
def busy():
    while time.time() < stop: rec(25)
for _ in range(3): threading.Thread(target=busy, daemon=True).start()
"""


def test_a_crash_writes_down_only_the_thread_that_crashed(data):
    """Walking through the stacks of threads that go on running is what ended Rangvo (26 Nov - 18 Dec 2026)."""
    r = _child(THREADS + "import faulthandler; crash.step('page video'); faulthandler._sigsegv()", data)
    assert r.returncode != 0
    rep = crash.check_last_run()
    text = rep.read_text(encoding="utf-8")
    assert crash.was_crash(rep) and "Stack (most recent call first)" in text and "Thread 0x" not in text
    assert crash.NOT_PYTHON not in text                                          # (it was a thread of Python's)
    assert "WHAT RANGVO DID LAST" in text and "page video" in text
    assert not list(crash.crash_dir().glob("steps.txt"))


@pytest.mark.skipif(os.name != "nt", reason="Windows' own exceptions")
def test_exceptions_a_library_catches_itself_are_harmless_on_windows(data):
    # (loaded before the busy threads start: on his PC the import alone took the whole 4 s against them – 0 exceptions)
    r = _child("import ctypes; raise_ = ctypes.WinDLL('kernel32').RaiseException\n" + THREADS + """
n = 0
while time.time() < stop:
    try: raise_(0xE24C4A02, 0, 0, None)
    except OSError: n += 1
print(n); sys.stdout.flush(); os._exit(0)
""", data)
    assert r.returncode == 0 and int(r.stdout) > 20, (r.returncode, r.stdout, r.stderr[-500:])   # (69 on his PC while he used it)
    text = next(crash.crash_dir().glob("native-*.txt")).read_text(encoding="utf-8")
    assert "Thread 0x" not in text.replace("Current thread 0x", "")
    assert not crash.was_crash(crash.check_last_run())


EVENT = """<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider
Name='Application Error'/><EventID>1000</EventID><TimeCreated SystemTime='2026-12-18T11:41:40.1234567Z'/></System>
<EventData><Data Name='AppName'>pythonw.exe</Data><Data>3.13.15150.1013</Data><Data>66b1</Data><Data>libmpv-2.dll</Data>
<Data>2.5.0.0</Data><Data>66b2</Data><Data>c0000005</Data><Data>0000000000012abc</Data><Data>0x6ea0</Data>
<Data>0x1dc</Data><Data>C:\\Users\\x\\pythonw.exe</Data></EventData></Event>"""


def test_the_report_names_the_library_windows_wrote_down(data, monkeypatch):
    n = crash.windows_note(EVENT)
    assert n["module"] == "libmpv-2.dll" and n["pid"] == 0x6ea0 and n["code"] == "c0000005"
    assert crash.windows_note("<broken") is None and crash.windows_note("<Event/>") is None
    assert "crashed in libmpv-2.dll 2.5.0.0" in crash._pick_note([n], 0x6ea0)
    assert crash._pick_note([n], 77) == "" and crash._pick_note([], 0x6ea0) == ""          # (another program's)
    monkeypatch.setattr(crash, "_windows_says", lambda info: crash._pick_note([n], info["pid"]))
    (crash.crash_dir() / "running.json").write_text(json.dumps({"pid": 0x6ea0, "started": time.time() - 60}))
    rep = crash.check_last_run()                                      # (Python wrote nothing: Windows still knows)
    assert crash.was_crash(rep) and "libmpv-2.dll" in rep.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows' own log")
def test_windows_log_can_be_read():
    got = crash._windows_log(time.time() - 60 * 86400)
    assert isinstance(got, list) and all(crash.windows_note(x) for x in got)


def test_the_steps_are_kept_only_while_the_app_runs(data):
    crash.step("nothing is open")                                      # (before the start: no file, no error)
    crash.start()
    for i in range(40):
        crash.step(f"step {i}")
    assert len((crash.crash_dir() / "steps.txt").read_text(encoding="utf-8").splitlines()) == 40
    assert crash._last_steps(crash.crash_dir()).splitlines()[-1].endswith("step 39") if os.name != "nt" else True
    crash.clean_exit()
    assert not list(crash.crash_dir().iterdir())


# ------------------------------------------------------------------ 3a: Quick edit's player in the helper process
needs_video = pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")


@pytest.fixture(scope="module")
def count(tmp_path_factory):
    """Every frame is one even grey that gets lighter with time: its brightness tells the moment."""
    d = tmp_path_factory.mktemp("m132")
    return _write(d / "count.mp4", [np.full((180, 320, 3), 20 + i, np.uint8) for i in range(200)], 25, SPEECH.format(d=8))


@pytest.fixture()
def quick(qapp_85, settings, data, monkeypatch):  # noqa: F811
    from udp.gui import quick_player
    from udp.gui.quick_edit import QuickEditTab
    monkeypatch.setattr(quick_player, "sound_device", lambda: True)
    vhelper.forgive()
    q = QuickEditTab(settings)
    q.resize(1300, 850)
    q.show()
    yield q
    q.close()
    vhelper.forgive()


def _open(app, q, f):
    q.add_files([f])
    assert _until(app, lambda: q.compare.before is not None and not q.player._preparing, 60)
    assert _until(app, lambda: q.player._ready and q.player.wait_idle(0.01), 20)


def _grey(img) -> float:
    return img.pixelColor(img.width() // 2, img.height() // 2).red()


@needs_video
def test_quick_edits_helper_dies_while_it_plays_and_it_goes_on_at_the_same_moment(qapp_85, quick, count):  # noqa: F811
    q = quick
    here = vcomp.OPENED[0]
    _open(qapp_85, q, count)
    pl = q.player
    q._set_slider(0)
    q.toggle_play()
    assert _until(qapp_85, lambda: pl.pos() > 1.0, 10)
    old = pl.helper.pid()
    was = pl.pos()
    pl.helper.pr.kill()
    said = []
    pl.said.connect(said.append)
    assert _until(qapp_85, lambda: pl.helper.pid() not in (0, old) and pl.helper.ready, 30)
    assert _until(qapp_85, lambda: pl.playing() and pl.pos() > was + 0.6, 15) and q._playing
    assert pl.pos() < was + 6 and any("restarted" in t for t in said)
    n = pl.rendered
    assert _until(qapp_85, lambda: pl.rendered > n + 10, 10)                       # (and the picture moves)
    assert abs(_grey(q.compare.before) - (20 + 25 * pl.frame_t)) < 6
    q.toggle_play()
    assert vcomp.OPENED[0] == here                                                  # (Rangvo itself decoded nothing)
    assert len(crash.helper_reports()) == 1


@needs_video
def test_a_video_that_crashes_every_decoder_doesnt_end_rangvo_in_quick_edit(qapp_85, quick, count, tmp_path,  # noqa: F811
                                                                             monkeypatch):
    import shutil
    bad = str(tmp_path / "bad.mp4")
    shutil.copyfile(count, bad)
    monkeypatch.setenv("UDP_TEST_CRASH_ON", "bad.mp4")
    q = quick
    said = []
    q.player.said.connect(said.append)
    q.add_files([bad])
    assert _until(qapp_85, lambda: bad in vhelper.UNREADABLE or any(os.path.samefile(bad, p)
                                                                     for p in vhelper.UNREADABLE), 90)
    assert _until(qapp_85, lambda: any("can't be read" in t for t in said), 20)
    pl = q.player
    assert _until(qapp_85, lambda: pl.wait_idle(0.01), 20) and pl.helper.running()      # (calm again: no loop)
    q.remove_file(bad)
    monkeypatch.delenv("UDP_TEST_CRASH_ON")
    _open(qapp_85, q, count)                                                             # (the next video is fine)
    assert _grey(q.compare.before) > 10


@needs_video
def test_the_helper_ends_when_quick_edit_has_no_video(qapp_85, quick, count):  # noqa: F811
    q = quick
    q.player._retire.setInterval(200)
    _open(qapp_85, q, count)
    pr = q.player.helper.pr
    q.remove_file(count)
    assert _until(qapp_85, lambda: pr.gone, 10) and q.player.helper is None and not mpv_setup.alive(q.player.p)
    _open(qapp_85, q, count)                                                             # (and is there again)
    assert q.player.helper.pr is not pr and _grey(q.compare.before) > 10


@needs_video
def test_many_timelines_in_turn_are_never_black(qapp_85, count):  # noqa: F811
    """The helper kept the 12 newest timelines, Rangvo's side thought it had 40: the first of 15 came out black."""
    from udp.gui.quick_player import _whole
    m = ve.probe(count)
    scenes = [_whole(m) for _ in range(vhelper.KEEP_PROJECTS + 4)]
    got = []
    h = vhelper.Helper()
    try:
        p = h.painter(0, lambda img, req: got.append(img))
        for turn in range(2):
            for q in scenes:
                n = len(got)
                p.request(q, 4.0, 64, 36, look="true")
                assert _until(qapp_85, lambda n=n: len(got) > n, 45), turn
                assert got[-1] is not None and abs(_grey(got[-1]) - 120) < 6, turn
    finally:
        h.close(3.0)


# ------------------------------------------------------------------ 3b: a page opened right after the start
@pytest.fixture()
def window(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui import idle_work
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    settings.download_dir = str(tmp_path / "dl")
    gate = {"open": False, "asked": []}

    class Slow(idle_work.WarmFiles):
        def _read(self):
            while not gate["open"] and not self.halt.is_set():             # (a slow disk)
                gate["asked"] = list(self.wanted)
                time.sleep(0.01)
    monkeypatch.setattr(idle_work, "warm_parts", lambda: Slow([], modules=idle_work.PAGE_PARTS))
    monkeypatch.delenv("UDP_NO_IDLE_BUILD", raising=False)
    db = Database(tmp_path / "x.db")
    m = DownloadManager(settings, db, autostart_loop=False)
    m.stop_queue()
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.gate = gate
    w.resize(1366, 768)
    w.show()
    yield w
    gate["open"] = True
    w.idle.stop()
    w._quitting = True
    w.close()
    w.deleteLater()
    qapp_85.processEvents()


def test_a_page_whose_parts_are_still_loading_opens_by_itself_and_never_holds_the_window(qapp_85, window):  # noqa: F811
    w = window
    t = time.monotonic()
    w.show_page("video")
    qapp_85.processEvents()
    assert time.monotonic() - t < 0.4                                       # (it was 3 s on his PC)
    assert w.current_page() == "video" and "video" not in w.page_widgets
    note = w._notes["video"]
    assert note.isVisible() and note.text() == "Opening Video & Audio…"
    assert w.nav_items["video"].isSelected()
    assert _until(qapp_85, lambda: w.gate["asked"] == ["video"], 5)            # (its parts come first)
    w.show_page("downloads")                                               # (changed his mind: nothing jumps)
    w.gate["open"] = True
    assert _until(qapp_85, lambda: "video" in w.idle.warm.loaded, 60)
    _until(qapp_85, lambda: False, 0.3)
    assert w.current_page() == "downloads"
    w.show_page("video")
    assert "video" in w.page_widgets and not w._notes and w.page("video").quick.isVisible()


def test_the_waiting_page_is_made_as_soon_as_its_parts_are_there(qapp_85, window):  # noqa: F811
    w = window
    w.show_page("pdf")
    assert w._notes["pdf"].text() == "Opening PDF Tools…"
    w.gate["open"] = True
    assert _until(qapp_85, lambda: "pdf" in w.page_widgets, 60) and w.current_page() == "pdf"
    assert not w._notes and _until(qapp_85, lambda: w.page("pdf").isVisible(), 5)


def test_code_that_needs_the_page_at_once_still_gets_it(qapp_85, window):  # noqa: F811
    w = window
    w.show_page("player")
    assert w.page("player") is w.page_widgets["player"] and not w._notes
    _until(qapp_85, lambda: False, 0.2)
    assert w.pages["player"].layout().count() == 2                          # (its head and the page, no note left)


def test_the_parts_loaded_in_the_background_have_no_import_circles():
    """Two threads loading a circle of modules from both ends could get half a module."""
    import ast
    from udp.gui.idle_work import PAGE_PARTS
    files = {}
    for f in (ROOT / "udp").rglob("*.py"):
        name = ".".join(f.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        files[name] = f

    def top(body):
        for n in body:
            if isinstance(n, ast.Import | ast.ImportFrom):
                yield n
            for part in ("body", "orelse", "finalbody", "handlers"):
                if isinstance(n, ast.If | ast.Try | ast.ExceptHandler | ast.ClassDef) and part != "test":
                    yield from top(getattr(n, part, []) or [])
    needs = {}

    def of(name):
        if name in needs:
            return needs[name]
        needs[name] = got = set()
        pack = name if files[name].name == "__init__.py" else name.rpartition(".")[0]
        for n in top(ast.parse(files[name].read_text(encoding="utf-8")).body):
            if isinstance(n, ast.Import):
                got |= {a.name for a in n.names if a.name in files}
                continue
            parts = pack.split(".")
            base = ".".join((parts[:len(parts) - n.level + 1] if n.level else []) + ([n.module] if n.module else []))
            got |= {x for x in [base, *(f"{base}.{a.name}" for a in n.names)] if x in files}
        got -= {name, "udp", "udp.gui", "udp.engine"}
        return got

    def walk(name, path):
        assert name not in path, " → ".join([*path, name])
        if name in done:
            return
        for x in of(name):
            walk(x, [*path, name])
        done.add(name)
    done: set = set()
    mine = [m for ms in PAGE_PARTS.values() for m in ms if m.startswith("udp")]
    assert len(mine) > 12
    for m in mine:
        walk(m, [])


# ------------------------------------------------------------------ 3c: the slow growth of the memory
@needs_video
def test_the_editors_small_pictures_dont_pile_up(qapp_85, settings, data, count, monkeypatch):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    try:
        monkeypatch.setattr(ed, "KEEP_THUMBS", 5)
        first = (count, 0.0)
        for i in range(12):
            made = ed._thumbs_made
            key = ed.timeline._key()
            assert ed.thumb(count, i * 0.5) is None
            assert _until(qapp_85, lambda made=made: ed._thumbs_made > made, 20)
            assert ed.timeline._key() != key                               # (the timeline shows it, also with a full store)
            assert ed.thumb(*first) is not None                            # (the one in use stays)
        assert len(ed._thumbs) == 5 and first in ed._thumbs and (count, 5.5) in ed._thumbs
        assert (count, 1.0) not in ed._thumbs
    finally:
        ed.dirty = False
        ed.shutdown()
        ed.deleteLater()


# ------------------------------------------------------------------ 5: the start
def test_the_start_asks_for_a_running_copy_only_when_there_is_one():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert src.index("if not system.claim_single_instance(APP_ID):") < src.index("send_to_running(settings.server_port")


def test_a_second_copy_hands_its_links_over_and_ends(data, tmp_path):
    """The real program twice: the second finds the first, hands over and ends with 0 – the first goes on."""
    env = dict(os.environ, UDP_DATA_DIR=str(data / "data"), QT_QPA_PLATFORM="offscreen", UDP_NO_BROWSER_REGISTER="1",
               UDP_NO_IDLE_BUILD="1", UDP_INSTANCE_TAG=f"second{os.getpid()}")
    cmd = [sys.executable, str(ROOT / "main.py"), "--minimized"]
    one = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log = data / "data" / "udp.log"
    try:
        end = time.monotonic() + 90
        while time.monotonic() < end and not (log.exists() and "started in" in log.read_text(encoding="utf-8")):
            assert one.poll() is None
            time.sleep(0.1)
        two = subprocess.run(cmd, env=env, timeout=90, capture_output=True, text=True)
        assert two.returncode == 0, two.stderr[-600:]
        assert one.poll() is None and log.read_text(encoding="utf-8").count("started in") == 1
    finally:
        # (the .venv's python.exe on Windows only starts the real one: that one is ended by its own number too)
        real = [int(p.stem.partition("-")[2]) for p in (data / "data" / "crash").glob("native-*.txt")]
        one.kill()
        one.wait(10)
        for pid in real:
            if pid != one.pid:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)


def test_the_start_doesnt_read_libraries_nothing_uses(tmp_path):
    """Qt's 3D charts, its OpenGL classes and httpx's command line were read from the drive at every start."""
    code = f"""
import sys; sys.path.insert(0, {str(ROOT)!r})
from PySide6.QtWidgets import QApplication
app = QApplication([])
from udp.gui import theme
theme.apply(app)
import udp.gui.main_window
from udp.engine import http_engine
assert not theme.icon("play").isNull() and http_engine.httpx.Client
print([m for m in ("PySide6.QtDataVisualization", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "click", "pygments")
       if m in sys.modules])
from PySide6 import QtOpenGLWidgets
import pygments
print("still there")
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, UDP_DATA_DIR=str(tmp_path), QT_QPA_PLATFORM="offscreen"))
    assert r.stdout.split("\n")[:2] == ["[]", "still there"], (r.stdout, r.stderr[-800:])


# ------------------------------------------------------------------ 6: what the built .exe checks about itself
@needs_video
def test_the_self_test_proves_the_helper_and_an_export(data):
    env = dict(os.environ, UDP_DATA_DIR=str(data / "data"), QT_QPA_PLATFORM="offscreen", UDP_NO_BROWSER_REGISTER="1",
               UDP_NO_IDLE_BUILD="1", UDP_INSTANCE_TAG=f"selftest{os.getpid()}")   # (never meets the test before it)
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "--selftest"], env=env, timeout=280, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", cwd=str(data), check=False)
    found = [f for f in [*data.rglob("selftest.txt"), ROOT / "selftest.txt"] if f.exists()]
    assert found, r.stderr[-800:]
    text = found[0].read_text(encoding="utf-8")
    assert "video helper and export" in text
    line = next(ln for ln in text.splitlines() if "video helper and export" in ln)
    assert "ok" in line and "made in the helper process" in line, line


# ------------------------------------------------------------------ 4: what his PC showed on 25 Dec 2026
def _line(text, size=22, gap=None, spread=0):
    """One printed line as a picture; gap: the width of a space, spread: extra room between the letters."""
    import cv2
    from PIL import ImageDraw, ImageFont
    f = ImageFont.truetype(str(ROOT / "assets/fonts/Inter-Regular.ttf"), size)
    img = Image.new("L", (1400, size * 2), 235)
    d, x = ImageDraw.Draw(img), 20.0
    for ch in text:
        d.text((round(x), size // 3), ch, font=f, fill=20)
        x += (gap or size * 0.3) if ch == " " else d.textlength(ch, font=f) + spread
    a = np.asarray(img)[:, :int(x) + 20]
    pts = [[0, 0], [a.shape[1], 0], [a.shape[1], a.shape[0]], [0, a.shape[0]]]
    return cv2.cvtColor(a, cv2.COLOR_GRAY2BGR), pts, x, a.shape[1]


@pytest.mark.parametrize(("printed", "read", "want"), [
    ("Ref: 7781-B. Contact: support@example.com, +91 98300", "Ref: 7781-B.Contact: support@example.com,+91 98300",
     ["Ref:", "7781-B.", "Contact:", "support@example.com,", "+91", "98300"]),
    ("Phone +91 98300 12345 after 14:45, room B.12", "Phone +9198300 12345 after 14:45, room B.12",
     ["Phone", "+91", "98300", "12345", "after", "14:45,", "room", "B.12"]),
    ("See www.example.org/a.html, version 2.3.1 or 1,234.50", "See www.example.org/a.html, version 2.3.1 or 1,234.50",
     None),                                                                      # (nothing missing: left alone)
])
def test_a_space_the_reader_left_out_is_seen_in_the_picture(printed, read, want):
    from udp import ppocr
    img, pts, end, wide = _line(printed)
    at, words, done = 0, [], printed
    for w in read.split():                                    # (each word's place, as the engine gives it)
        letters, i = 0, at
        while letters < len(w):
            letters += done[i] != " "
            i += 1
        x0, x1 = (_line(done[:k].rstrip())[2] for k in (at, i))
        x0 = _line(done[:at])[2] if at else 20.0
        words.append((w, x0 / wide, x1 / wide))
        at = i + 1
    got = ppocr.missing_spaces(img, pts, read, words)
    assert (got and [g[1] for g in got]) == want
    if want:
        xs = [x for g in got for x in g[2:]]
        assert xs == sorted(xs) and [read.split()[g[0]] for g in got] == [
            next(r for r in read.split() if w in r) for w in want]                 # (in order, each from its own word)


def test_spaced_out_letters_and_handwriting_are_left_alone():
    from udp import ppocr
    assert ppocr.word_gaps([(10 * i, 10 * i + w) for i, w in enumerate([2, 3, 5, 4, 6, 8, 7, 9, 5, 3])], 30) == []
    assert ppocr.word_gaps([(0, 9), (20, 22)], 30) == []                        # (too little to tell)
    img, pts, _end, _w = _line("C O N T E N T S : A L L", spread=9, gap=9)
    assert ppocr.missing_spaces(img, pts, "CONTENTS:ALL", [("CONTENTS:ALL", 0.0, 1.0)]) is None


def test_the_packs_states_dont_wait_for_the_disk_use(qapp_85, settings, monkeypatch):  # noqa: F811
    """On his PC adding up the sizes took longer than 10 s (USB drive, busy) and every state was empty until then."""
    import threading
    from udp import packs
    from udp.gui.features_page import FeaturesPage
    go = threading.Event()
    real = packs.disk_use
    monkeypatch.setattr(packs, "disk_use", lambda s=None: go.wait(30) and real(s))
    page = FeaturesPage(settings)
    try:
        page.show()
        assert _until(qapp_85, lambda: all(page.items[p].text(2) for p in packs.ALL), 20)
        rows = page.disk.topLevelItemCount()
        assert rows == len(packs.disk_names()) + 1 and page.disk.topLevelItem(0).text(2) == "…"
        go.set()
        assert _until(qapp_85, lambda: page.disk.topLevelItem(0).text(2) != "…", 60)
        assert page.disk.topLevelItemCount() == rows and "…" not in page.disk.topLevelItem(rows - 1).text(2)
    finally:
        go.set()
        page.close()
        page.deleteLater()


def test_the_autosave_asks_the_disk_only_when_a_copy_is_kept(data, monkeypatch):
    """Every few seconds the window waited for the disk, also with no PDF open (a second freeze in test_phase92)."""
    from udp import recovery
    from udp.gui.pdf_page import PdfToolsPage

    class Page:
        _rec_seen: dict = {}
        _unsaved_docs = staticmethod(dict)
    asked = []
    real = recovery.mine
    monkeypatch.setattr(recovery, "kept", set())
    monkeypatch.setattr(recovery, "mine", lambda: asked.append(1) or real())
    PdfToolsPage.autosave(Page)
    assert not asked
    k = recovery.save("edit", str(data / "a.pdf"), b"%PDF")
    assert recovery.kept == {k}
    PdfToolsPage.autosave(Page)                                       # (closed since: its copy goes)
    assert asked and not recovery.kept and not real()
    PdfToolsPage.autosave(Page)
    assert len(asked) == 1


def test_a_damaged_ffmpeg_is_never_started_on_windows(tmp_path, monkeypatch):
    """25 Dec: a test's made-up ffmpeg.exe (a text file) was started to ask its version – the run stood still for 89 minutes."""
    import types

    from udp import engines
    text, dos, real = (tmp_path / n for n in ("text.exe", "dos.exe", "real.exe"))
    text.write_text("#!/bin/sh\necho ffmpeg version 0.5-old\n")
    dos.write_bytes(b"MZ" + bytes(200))
    real.write_bytes(b"MZ" + bytes(58) + (128).to_bytes(4, "little") + bytes(64) + b"PE\0\0" + bytes(50))
    assert [engines._is_program(p) for p in (text, dos, real, tmp_path / "gone.exe")] == [False, False, True, False]
    ran = []
    monkeypatch.setattr(engines, "_WINDOWS", True)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: ran.append(cmd[0]) or types.SimpleNamespace(
        stdout="ffmpeg version 7.1-full_build"))
    assert engines._ffmpeg_version_of(text) == engines._ffmpeg_version_of(dos) == "" and not ran
    assert engines._ffmpeg_version_of(real) == "7.1" and ran == [str(real)]
