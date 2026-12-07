"""Phase 109 – stability: a stopped mpv player is never used again, the Editor's play button doesn't build a new icon
25 times a second, Python's garbage collector runs on the GUI thread only, a test process ends with its result
(no crash while Python closes), and a crash report says when the crash was outside Python.
(tests/test_phase109.py is the free models' Cinema Log file – a different thing with the same number.)"""
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import ClassVar

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def qapp_109():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _until(app, cond, secs=10.0):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _mpv():
    from udp import mpv_setup
    mod = mpv_setup.load()
    if mod is None:
        pytest.skip("no mpv engine on this PC")
    return mod


def _run(code: str, timeout=120, cwd=ROOT) -> subprocess.CompletedProcess:
    """Run Python code in a process of its own – a crash there is a failed test here, not the end of this run."""
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.pop("UDP_TEST_FULL_EXIT", None)
    return subprocess.run([sys.executable, "-c", code], check=False, cwd=str(cwd), env=env, capture_output=True,
                          text=True, timeout=timeout)


# ------------------------------------------------------------------ 1. a stopped player is never used again
def test_a_closed_player_ignores_every_late_call():
    """The Player's engine after shutdown: stop, seek, a key, text on screen, a frame step, the controls, a new
    file – before Phase 109 the first of these handed mpv an empty handle and Windows ended the app."""
    _mpv()
    r = _run(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        from PySide6.QtWidgets import QApplication
        app = QApplication([])
        from udp import config, mpv_setup
        from udp.gui.player_page import MpvEngine
        e = MpvEngine(mpv_setup.load(), config.Settings())
        p = e.ensure()
        assert mpv_setup.alive(p)
        e.terminate()
        assert e.p is None and e.closed and not mpv_setup.alive(p)
        e.stop(); e.seek(5.0); e.seek(1.0, relative=True); e.show_text("late"); e.frame_step(); e.frame_step(True)
        e.osc(True); e.set("pause", True); e.toggle(); e.play(); e.pause(); e.set_volume(50); e.set_ab(1.0, 2.0)
        st = e.state()
        assert st["paused"] is True and st["pos"] == 0.0 and e.tracks() == []
        try:
            e.load("nothing.mp4")
            raise SystemExit("a closed player started again")
        except RuntimeError:
            pass
        e.terminate()                                   # (twice is fine)
        print("SURVIVED")
    """))
    assert r.returncode == 0 and "SURVIVED" in r.stdout, (r.returncode, r.stdout[-800:], r.stderr[-1500:])


def test_every_player_is_known_and_stopped_once():
    mod = _mpv()
    from udp import mpv_setup
    a = mpv_setup.track(mod.MPV(vo="null", ao="null", idle="yes"))
    b = mpv_setup.track(mod.MPV(vo="null", ao="null", idle="yes"))
    assert mpv_setup.alive(a) and mpv_setup.alive(b)
    mpv_setup.stop(a)
    assert not mpv_setup.alive(a) and a.handle is None and mpv_setup.alive(b)
    mpv_setup.stop(a)                                   # (a stopped player is left alone)
    assert mpv_setup.stop_all() >= 1 and not mpv_setup.alive(b)
    assert mpv_setup.stop_all() == 0
    assert not mpv_setup.alive(None)


def test_the_editor_monitor_lets_go_before_stopping(qapp_109):
    mod = _mpv()  # noqa: F841
    from udp import mpv_setup
    from udp.gui.video_editor import Monitor
    m = Monitor()
    p = m._engine()
    assert p is not None and mpv_setup.alive(p), m.error
    assert p.load_scripts is False                      # (no Lua scripts in the Editor's player)
    m.shutdown()
    assert m.p is None and not mpv_setup.alive(p)
    assert m.playing() is False and m._get("pause", "default") == "default"
    m.play(True)
    m.seek(1.0)
    m.show_preview(None, 0.0, True, (640, 360, 25.0))  # (none of these reach the stopped player)
    m.close()


# ------------------------------------------------------------------ 2. the Editor's play button and its poll
def test_the_play_button_gets_a_new_icon_only_when_play_pause_changes(qapp_109, settings, monkeypatch):
    from udp.gui import video_editor as vemod
    ed = vemod.EditorTab(settings)
    try:
        state = {"on": True}
        monkeypatch.setattr(ed.monitor, "playing", lambda: state["on"])
        monkeypatch.setattr(ed.monitor, "pos", lambda: ed.playhead)
        made = []
        real = vemod.theme.icon
        monkeypatch.setattr(vemod.theme, "icon", lambda name, *a, **k: made.append(name) or real(name, *a, **k))
        for _ in range(25):                             # (one second of playing at the 40 ms poll)
            ed._follow_playback()
        assert made == ["pause"] and ed.play_b.property("playing") is True
        state["on"] = False
        for _ in range(25):
            ed._follow_playback()
        assert made == ["pause", "play"] and ed.play_b.property("playing") is False
    finally:
        ed.dirty = False
        ed.shutdown()
        ed.close()


def test_shutting_the_editor_stops_its_playback_poll(qapp_109, settings):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    assert ed._poll.isActive()
    ed.dirty = False
    assert ed.shutdown()
    assert not ed._poll.isActive() and ed.monitor.p is None
    ed.close()


# ------------------------------------------------------------------ 3. garbage collected on the GUI thread only
class _Marked:
    """A thing in a reference cycle (only the garbage collector frees it) that notes the thread that freed it."""
    freed: ClassVar[list] = []

    def __init__(self):
        from PySide6.QtCore import QObject
        self.me = self                                  # (the cycle)
        self.qt = QObject()                             # (a Qt object inside it, as in a real widget's closure)

    def __del__(self):
        _Marked.freed.append(threading.current_thread().name)


def test_garbage_from_a_worker_thread_is_freed_on_the_gui_thread(qapp_109):
    import gc

    from udp.gui import gc_guard
    gc_guard.uninstall()
    try:
        assert gc_guard.install(qapp_109) and not gc.isenabled() and gc_guard.installed()
        _Marked.freed.clear()

        kept = []

        def worker():
            _Marked()                                   # (garbage at once – a cycle)
            kept.extend([i] for i in range(5000))       # (far past Python's limit: its collector would start here)
        t = threading.Thread(target=worker, name="udp-worker")
        t.start()
        t.join()
        assert _Marked.freed == []                      # (not freed in the worker)
        assert _until(qapp_109, lambda: _Marked.freed, 10)
        assert _Marked.freed == [threading.main_thread().name]
        assert not gc_guard.install(qapp_109)          # (once)
    finally:
        gc_guard.uninstall()
        kept.clear()
    assert gc.isenabled() and not gc_guard.installed()


def test_the_app_switches_the_guard_on_at_start():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    i_app, i_guard = src.index("app = QApplication(sys.argv)"), src.index("gc_guard.install(app)")
    i_exec, i_stop = src.index("rc = app.exec()"), src.index("mpv_setup.stop_all()")
    assert i_app < i_guard < i_exec < i_stop < src.index("server.stop()", i_exec)


# ------------------------------------------------------------------ 4. a test process ends with its result
@pytest.mark.parametrize("fails", [False, True])
def test_a_test_file_that_leaves_qt_and_a_player_open_ends_with_its_result(tmp_path, fails):
    """The 27 files that passed every test and then crashed while Python closed: a test that leaves a window, an
    Editor, a running mpv player (polled by a timer) and PyAV loaded – the process ends with pytest's own result."""
    t = tmp_path / "test_leaves_things_open.py"
    t.write_text(textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {str(ROOT)!r})
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

        def test_leave_it_all_open(settings):
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication, QWidget
            app = QApplication.instance() or QApplication([])
            w = QWidget(); w.resize(300, 200); w.show()
            from udp.gui.video_editor import EditorTab
            ed = EditorTab(settings); ed.show()
            from udp import mpv_setup
            mod = mpv_setup.load()
            if mod is not None:
                p = mpv_setup.track(mod.MPV(vo="null", ao="null", idle="yes"))
                timer = QTimer(); timer.timeout.connect(lambda: p.idle_active); timer.start(10)
                globals()["_keep"] = (p, timer)
            try:
                import av  # noqa: F401
            except ImportError:
                pass
            for _ in range(20):
                app.processEvents()
            globals()["_open"] = (w, ed)
            assert {not fails}
    """), encoding="utf-8")
    env = dict(os.environ)
    env.pop("UDP_TEST_FULL_EXIT", None)
    # (6 Dec, the owner's 13:14 run: the failing child was still running after 5 minutes. Now a child that hangs in
    #  its test prints every thread's stack after 60 s (faulthandler_timeout), and one that hangs after its last
    #  test does the same through conftest's watchdog – the stacks show up here instead of a bare time-out.)
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.conftest",
                            "-o", "faulthandler_timeout=60", "--basetemp", str(tmp_path / "child-tmp"), str(t)],
                           check=False, cwd=str(ROOT), env=env,
                           capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        got = "".join(x.decode("utf-8", "replace") if isinstance(x, bytes) else (x or "") for x in (e.stdout, e.stderr))
        pytest.fail(f"the test process was still running after 5 minutes:\n{got[-4000:]}")
    out = r.stdout + r.stderr
    hung = "Timeout (" in out                     # (faulthandler's stack dump: it hung before it ended)
    if fails:
        assert r.returncode == 1 and "1 failed" in out and not hung, (r.returncode, out[-4000:])
    else:
        assert r.returncode == 0 and "1 passed" in out and not hung, (r.returncode, out[-4000:])


# ------------------------------------------------------------------ 5. the crash report says "outside Python"
def _report_from(dump: str, monkeypatch, tmp_path) -> str:
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    from udp import crash
    d = crash.crash_dir()
    (d / "native-1.txt").write_text(dump, encoding="utf-8")
    (d / "running.json").write_text(json.dumps({"pid": 1, "started": time.time(), "version": "2.67.0"}),
                                    encoding="utf-8")
    rep = crash.check_last_run()
    assert rep is not None
    return rep.read_text(encoding="utf-8")


def test_a_crash_outside_python_is_said(monkeypatch, tmp_path):
    from udp import crash
    dump = ("Windows fatal exception: access violation\n\nThread 0x0001 (most recent call first):\n"
            '  File "udp\\gui\\video_editor.py", line 690 in playing\n  File "main.py", line 237 in main\n')
    text = _report_from(dump, monkeypatch, tmp_path)
    assert "Rangvo crashed." in text and crash.NOT_PYTHON in text


def test_a_crash_in_python_code_has_no_such_line(monkeypatch, tmp_path):
    from udp import crash
    dump = ("Windows fatal exception: access violation\n\nCurrent thread 0x0001 (most recent call first):\n"
            '  File "main.py", line 237 in main\n')
    text = _report_from(dump, monkeypatch, tmp_path)
    assert "Rangvo crashed." in text and crash.NOT_PYTHON not in text
