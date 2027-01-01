"""Rangvo (formerly Universal Downloader Pro) – start here.

    python main.py                 open the app
    python main.py <url> [<url>]   open the app (or the running one) with links to add
    python main.py --cli …         the command line (udp.bat; see API.md)
    python main.py --cleanup       remove the app's registry entries (the uninstaller runs this – Phase 26)
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import time

_T0 = time.perf_counter()                        # Phase 77: how long the start takes (written to udp.log)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from udp import APP_ID, APP_NAME, config, paths  # noqa: E402


def setup_logging() -> None:
    handler = logging.handlers.RotatingFileHandler(paths.log_file(), maxBytes=2_000_000,
                                                   backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if not getattr(sys, "frozen", False):
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        root.addHandler(console)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # errors nobody catches (in window callbacks, threads, start-up) go to udp.log instead of nowhere –
    # the .exe has no console to print them to
    def hook(kind, value, tb):
        if not issubclass(kind, KeyboardInterrupt):
            logging.getLogger("udp").error("Unexpected error", exc_info=(kind, value, tb))
            _tell_window(kind, value)
        sys.__excepthook__(kind, value, tb)
    sys.excepthook = hook
    threading.excepthook = lambda a: logging.getLogger("udp").error(
        "Unexpected error in thread %s", getattr(a.thread, "name", "?"),
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def _tell_window(kind, value) -> None:
    """Phase 61: an error nobody expected (in a button's code) is said in one plain line in the window's status bar
    – not a traceback, and not silence; the details stay in udp.log."""
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None or threading.current_thread() is not threading.main_thread():
            return
        text = " ".join(str(value).split())[:140] or kind.__name__
        from udp import explain, paths
        h = explain.explain(value)                         # Phase 83: a known cause in plain words
        msg = (f"{h.title} – {h.text}" if h else
               f"Something went wrong ({text}) – nothing else is affected; the details are in "
               f"{paths.log_file()}.")
        for w in app.topLevelWidgets():                    # (every open window of the app: the main one and
            if w.isVisible() and hasattr(w, "statusBar") and callable(w.statusBar):   # pages in their own windows)
                w.statusBar().showMessage(msg, 20000)
    except Exception:  # noqa: BLE001  (the hook itself must never fail)
        pass


def main() -> int:
    from udp import native_host
    if native_host.is_host_call(sys.argv):                   # started by the browser for the extension
        return native_host.run()
    if len(sys.argv) > 1 and sys.argv[1] == "--cleanup":          # the uninstaller (Phase 26)
        return cleanup()
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":              # udp.bat: the command line (API.md)
        from udp import cli
        return cli.main(sys.argv[2:])
    if len(sys.argv) > 2 and sys.argv[1] == "--pdf-job":        # helper process for heavy PDF work
        try:
            from udp.pdf_jobs import child
            return child(sys.argv[2])
        except BaseException as e:  # noqa: BLE001  (e.g. a missing module in the .exe: tell the app why)
            import json
            import traceback
            res = os.path.join(os.path.dirname(os.path.abspath(sys.argv[2])), "result.json")
            with open(res, "w", encoding="utf-8") as f:
                json.dump({"error": f"PDF helper failed: {e.__class__.__name__}: {e}",
                           "trace": traceback.format_exc()[-2000:]}, f)
            return 1
    if len(sys.argv) > 2 and sys.argv[1] == "--video-helper":   # Phase 137: decodes and plays for the Editor (vhelper.py)
        from udp import vhelper_child
        return vhelper_child.main(sys.argv[2])
    if len(sys.argv) > 2 and sys.argv[1] == "--ytdlp-repair":   # Phase 134: a newer yt-dlp for a site that changed
        from udp import heal
        return heal.main(sys.argv[2])
    setup_logging()
    log = logging.getLogger("udp")
    from udp.engine.media_engine import use_updated_ytdlp
    use_updated_ytdlp()                                      # a newer yt-dlp from "Update yt-dlp" (Phase 26)
    settings_existed = paths.settings_file().exists()       # (Phase 74: a fresh install is asked which packs)
    settings = config.load()
    args = []
    for a in sys.argv[1:]:
        if a.startswith("-"):
            continue
        if os.path.isfile(a) and a.lower().endswith(".torrent"):
            from pathlib import Path
            a = Path(a).resolve().as_uri()           # double-clicked .torrent file
        args.append(a)

    # Single instance: if the app is already running, hand the links over and exit.
    # Phase 26: a second copy must never open the same udp.db, even if the running one doesn't answer yet
    # Phase 132: the lock is asked first. Asking the running copy first cost every start 1.5 s: Windows lets a try to
    # reach a port nobody listens on wait until its time is up
    from udp.server import LocalServer, send_to_running
    from udp import system
    if not system.claim_single_instance(APP_ID):
        if send_to_running(settings.server_port, {"urls": args, "ask": True} if args else {"show": True}):
            return 0
        # (no "import time" here: it would make `time` local to all of main() and break started() below – the
        # module's own import is used; a test checks the app starts without an error)
        for _ in range(10):                          # (it may still be starting: try handing over a little longer)
            time.sleep(1)
            if send_to_running(settings.server_port, {"urls": args, "ask": True} if args else {"show": True}):
                return 0
        log.warning("another copy is running but doesn't answer – not starting a second one")
        return 3

    # Phase 77: did the last run crash or end without closing? (a report on this PC – nothing is sent);
    # from here native crashes are written down too
    from udp import crash
    try:
        last_run = crash.check_last_run()
        crash.start()
    except Exception:  # noqa: BLE001 - the crash notes must never stop the app starting
        log.exception("crash notes not available")
        last_run = None

    from PySide6.QtWidgets import QApplication
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)  # taskbar icon
        except Exception:  # noqa: BLE001
            pass
        try:                    # Phase 99: notifications say "Rangvo", not the ID (a registry value – no program run)
            from udp import system
            from udp.tools import resource_path
            ico = resource_path("assets/icon.png")
            system.register_app_name(APP_ID, APP_NAME, str(ico) if ico.exists() else "")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)        # keeps running in the tray
    # Phase 109: Python's garbage collector only on this thread, between events (it freed Qt objects in the middle
    # of a paint or in a worker thread)
    from udp.gui import gc_guard
    gc_guard.install(app)

    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.engine.media_engine import is_media_url
    from udp.gui import theme
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    from udp.postprocess import PostProcessor

    theme.apply(app, settings.skin)
    db = Database()
    try:
        db.drop_test_leftovers()                          # (Phase 61: rows old test runs left in the real list)
    except Exception:  # noqa: BLE001
        logging.getLogger("udp").exception("couldn't tidy the download list")
    converter = ConverterQueue(settings, db)
    manager = DownloadManager(settings, db)
    manager.postprocessors.append(PostProcessor(converter))
    from udp.safescan import scan_postprocessor          # Phase 40: scan finished programs with Windows Defender
    manager.postprocessors.append(scan_postprocessor)
    from udp.content_check import content_postprocessor  # Phase 45: a web page / disguised program fails – first
    manager.postprocessors.insert(0, content_postprocessor)
    bridge = Bridge()
    win = MainWindow(manager, converter, bridge)

    server = LocalServer(settings.server_port, bridge, manager, settings=settings)
    if not server.start_ipc():
        log.warning("private channel not available")
    manager.cookie_source = server.browsers.cookies_for          # logins from the browser (Phase 24)
    manager.browser_linked = lambda: bool(server.browsers.browsers())     # Phase 134
    manager.stream_source = server.browsers.streams_for          # Phase 134: the streams its player loaded
    win.grabber.browser_link = server.browsers                   # Phase 104: "Through my browser" in the Grabber
    if (settings.http_api or settings.api_enabled) and not server.start():
        log.warning("local HTTP port %s is busy", settings.server_port)
        win.statusBar().showMessage(
            f"The local HTTP port {settings.server_port} is in use – change it in Settings → Browser", 15000)

    def register_browsers():
        try:
            log.info("browser link registered for: %s", ", ".join(native_host.register()) or "no browser")
        except Exception:  # noqa: BLE001
            log.exception("couldn't register the browser link")
        if getattr(sys, "frozen", False) and not os.environ.get("UDP_NO_BROWSER_REGISTER"):
            try:                # 7 Dec 2026: links that still name UniversalDownloaderPro.exe → Rangvo.exe
                from udp import system as _system
                if fixed := _system.refresh_links():
                    log.info("pointed at this program again: %s", ", ".join(fixed))
            except Exception:  # noqa: BLE001
                log.exception("couldn't refresh the start-with-Windows / torrent links")
    threading.Thread(target=register_browsers, daemon=True).start()

    # warm up the site lists so the first paste is instant (gallery-dl's link patterns: asked once from the
    # separate gallery-dl program and kept – Phase 37)
    def warm():
        from udp.engine.gallery_engine import is_gallery_url
        is_media_url("https://www.youtube.com/watch?v=x")
        is_gallery_url("https://www.deviantart.com/a/art/b-1")
    threading.Thread(target=warm, daemon=True).start()

    def sweep():                                         # Phase 45: the app's own temp leftovers from a crash
        from udp.health import human, startup_sweep
        n, freed = startup_sweep()
        if n:
            log.info("removed %d leftover temp item(s) from an earlier session (%s)", n, human(freed))
    threading.Thread(target=sweep, daemon=True).start()

    if "--selftest" in sys.argv:
        rc = selftest(win, server)
        crash.clean_exit()
        return rc

    from udp import packs                                   # Phase 74: feature packs and the engine update rule
    ask = packs.first_start(settings, settings_existed)
    if not ask:
        win.apply_packs()
    if not (settings.start_minimized or "--minimized" in sys.argv):
        win.show()
    from PySide6.QtCore import QTimer
    if ask:
        QTimer.singleShot(400, win.ask_packs)
    else:
        QTimer.singleShot(3500, win.show_welcome)          # Phase 93: the first-run card, once
    QTimer.singleShot(8000, win.check_engine_updates)
    if getattr(sys, "frozen", False):                       # 31 Dec 2026: "Update Rangvo" (udp/self_update.py)
        QTimer.singleShot(1500, lambda: win.after_update(sys.argv[1:]))

    def started():                                   # Phase 77: the start time, for the log and Health
        crash.startup_seconds = round(time.perf_counter() - _T0, 2)
        log.info("started in %.2f s", crash.startup_seconds)
        crash.step("the window is up")               # (Phase 132: for the crash report)
    QTimer.singleShot(0, started)
    if last_run is not None:
        QTimer.singleShot(1500, lambda: win.last_run_notice(last_run))
    QTimer.singleShot(2500, win.offer_recovery)      # Phase 82: unsaved PDF changes kept from before
    QTimer.singleShot(4000, lambda: win.relocate_downloads([win.s.download_dir]))   # 2.45.1: a renamed folder
    if args:
        bridge.add_request.emit({"urls": args, "ask": True})

    rc = app.exec()
    crash.step("closing")
    from udp.gui import print_job
    print_job.wait_all()                                     # (Phase 131: the printer's driver finishes its job)
    # Phase 109: any mpv still open stops while Qt is still here
    from udp import mpv_setup
    mpv_setup.stop_all()
    server.stop()
    manager.shutdown()
    converter.shutdown()
    config.save(settings)
    db.close()
    crash.clean_exit()                               # (last: a crash while closing is written down too)
    return rc


def cleanup() -> int:
    """Undo everything the app wrote to the registry: browser link, start with Windows, magnet/.torrent, the name
    on notifications."""
    from udp import native_host, system
    for step in (native_host.unregister, lambda: system.set_autostart(False), system.unassociate_torrents,
                 lambda: system.unregister_app_name(APP_ID)):                 # (Phase 99: the notification name)
        try:
            step()
        except Exception:  # noqa: BLE001 - uninstalling must never stop half-way
            pass
    return 0


def selftest(win, server) -> int:
    """Rangvo.exe --selftest (7 Dec 2026: the program file is Rangvo.exe – until then UniversalDownloaderPro.exe):
    loads every page and engine, writes selftest.txt."""
    import json
    import traceback
    report = {}

    def check(name, fn):
        try:
            v = fn()
            report[name] = "ok" + (f" ({v})" if v else "")
        except Exception as e:  # noqa: BLE001
            report[name] = f"FAILED: {e.__class__.__name__}: {e}"
            traceback.print_exc()

    from udp.gui.main_window import NAV
    for _g, items in NAV:
        for key, *_ in items:
            check(f"page {key}", lambda k=key: win.page(k).__class__.__name__)
    check("yt-dlp", lambda: __import__("yt_dlp.version", fromlist=["x"]).__version__)
    # (Phase 37: a separate program – never loaded into the app)
    from udp.engine import gallery_engine
    check("gallery-dl", lambda: (v := gallery_engine.version()) != "?" and v or (_ for _ in ()).throw(
        RuntimeError("the separate gallery-dl program didn't answer")))
    check("libtorrent", lambda: __import__("libtorrent").__version__)
    check("pymupdf", lambda: __import__("pymupdf").VersionBind)
    check("pillow-heif", lambda: __import__("pillow_heif").__version__)
    check("readability (news articles)", lambda: __import__("readability") and __import__("lxml_html_clean") and "")
    check("rawpy", lambda: __import__("rawpy").__version__)

    def feature_packs():                                # (Phase 74: what each chosen pack still needs)
        from udp import packs
        out = []
        for pid in packs.chosen(win.s):
            m = packs.missing(pid)
            out.append(f"{packs.BY_ID[pid].name}: " + ("ready" if m.ready else "needs " + ", ".join(
                [*m.modules, *m.engines])))
        return "; ".join(out)
    check("feature packs", feature_packs)

    def shared_engines():                               # (Phase 74: each engine's version in use)
        from udp import engines
        return "; ".join(f"{s.name}: {s.version or 'not installed'}" for s in
                         (engines.status(e) for e in engines.ENGINES))
    check("shared engines", shared_engines)

    def compositor():                                   # (Phase 53: the video editor's monitor and layered export)
        from udp import vcomp, vedit
        if not vcomp.available():
            raise RuntimeError("PyAV is missing – run setup.bat again (the editor falls back to mpv's picture)")
        img = vcomp.Compositor().render(vedit.Project.new(), 0.0, 64, 36)
        if img.isNull():
            raise RuntimeError("no picture")
        return __import__("av").__version__
    check("video compositor (PyAV)", compositor)

    def video_helper():
        """Phase 132: the helper process really starts from this program, paints a picture of a video and makes an
        export – in the built .exe this can fail although every test from source passes."""
        import subprocess
        import tempfile
        from udp import converter, vcomp, vedit, vhelper
        from udp.tools import ffmpeg_exe
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            clip = os.path.join(d, "clip.mp4")
            subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=320x180:r=25:d=2",
                            "-f", "lavfi", "-i", "sine=d=2", "-pix_fmt", "yuv420p", "-c:a", "aac", clip], check=True,
                           timeout=60, creationflags=0x08000000 if os.name == "nt" else 0)
            p = vedit.Project.new()
            m = vedit.probe(clip)
            p.media[m.id] = m
            p.place(m.id, p.tracks_of("video")[-1].id, 0.0)
            here, got, there = vcomp.OPENED[0], [], threading.Event()
            h = vhelper.Helper()
            try:
                h.painter(0, lambda img, _req: (got.append(img), there.set())).request(p, 1.0, 64, 36)
                there.wait(60)
            finally:
                h.close(5.0)
            if not got or got[0] is None or got[0].pixelColor(32, 18).red() < 200:
                raise RuntimeError("no picture came back from the helper")
            out = vedit.export(p, os.path.join(d, "out.mp4"), size=(320, 180))
            if converter.probe_media(out).duration < 1.5:
                raise RuntimeError("the export is too short")
            if vcomp.OPENED[0] != here:
                raise RuntimeError("the video was decoded in the app's own process")
        return "picture and export made in the helper process"
    check("video helper and export", video_helper)

    def speech():                                       # (Phase 56: voice detection runs; Whisper models are optional)
        import numpy as np

        from udp import vsmart
        if not vsmart.available():
            raise RuntimeError("faster-whisper is missing – run setup.bat again (smart editing needs it)")
        vsmart.speech_spans(np.zeros(16000, np.float32))
        have = [k for k in vsmart.WHISPER_MODELS if vsmart.have_model(k)]
        return "voice detection ok; speech models on this PC: " + (", ".join(have) or "none yet (downloaded when used)")
    check("smart editing (faster-whisper)", speech)

    def sound_studio():
        """Phase 57: every effect's FFmpeg filters run, and whether there is a microphone for voice-overs."""
        import subprocess
        from udp import vaudio
        from udp.tools import ffmpeg_exe
        af = ",".join(vaudio.chain([vaudio.default(k)] + ([{"type": k, "db": -3}] if k == "gain" else []))
                      or "anull" for k in vaudio.EFFECTS)
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-v", "error", "-f", "lavfi", "-i",
                            "sine=f=440:d=0.3:sample_rate=48000", "-af", "aformat=channel_layouts=stereo," + af,
                            "-f", "null", "-"], capture_output=True, text=True, timeout=60,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "the effects don't run").strip()[-200:])
        try:
            from PySide6.QtMultimedia import QMediaDevices
            mics = len(QMediaDevices.audioInputs())
        except Exception:  # noqa: BLE001
            mics = 0
        return f"{len(vaudio.EFFECTS)} effects ok; microphones: {mics}"
    check("sound studio (effects)", sound_studio)

    def editor_speed():
        """Phase 58: optical flow (OpenCV) and which graphics-card decoders PyAV has / one that works here."""
        from udp import vcache
        types = vcache.hw_types()
        hw = vcache.hw_probe() if types else ""
        return (f"optical flow {'ok' if vcache.flow_available() else 'missing (OpenCV)'}; graphics-card decoding: "
                f"{hw or 'none working'} (known: {', '.join(types) or 'none'})")
    check("editor speed (optical flow, graphics card)", editor_speed)

    def editor_exchange():
        """Phase 59: every built-in template builds, and a timeline goes out as Final Cut XML / OTIO and back in."""
        import tempfile
        from udp import vedit, vexchange, vtemplates
        for key in vtemplates.BUILTIN:
            vtemplates.builtin(key)
        p = vtemplates.builtin("intro")
        with tempfile.TemporaryDirectory() as d:
            vexchange.export_xmeml(p, os.path.join(d, "t.xml"))
            vexchange.import_timeline(os.path.join(d, "t.xml"))
            vedit.save_otio(p, os.path.join(d, "t.otio"))
            q, _n = vexchange.import_timeline(os.path.join(d, "t.otio"))
            if len(q.clips) != len(p.clips):
                raise RuntimeError("the OTIO round trip lost clips")
        return f"{len(vtemplates.BUILTIN)} templates; OTIO / Final Cut XML / FCPXML / EDL"
    check("editor exchange (templates, OTIO, XML)", editor_exchange)

    def scan_quality():                                # Phase 60
        import numpy as np
        from udp import docscan as ds
        from udp import scanner
        from udp.gui import printing as pr
        img = np.full((120, 160, 3), (190, 226, 240), np.uint8)
        img[55:65, 40:120] = 30
        out = ds.apply_strokes(img, [{"pts": [[0.25, 0.5], [0.75, 0.5]], "r": 0.06, "mode": "paper"},
                                     {"pts": [[0.5, 0.2]], "r": 0.03, "mode": "heal"}])
        if np.abs(out[60, 80].astype(int) - (190, 226, 240)).max() > 12:
            raise RuntimeError("the retouch brush doesn't match the paper")
        if pr.chosen_pages("custom", 10, custom="1-3, 7", reverse=True) != [6, 2, 1, 0]:
            raise RuntimeError("the page choice for printing is wrong")
        return (f"up to {max(scanner.DPIS)} dpi (2400-dpi A4 ≈ {scanner.megapixels(2400, 'a4'):.0f} MP opens); "
                f"retouch: {', '.join(ds.WHITEOUT_MODES)}; print: pages, reverse, 1/2/4 per sheet")
    check("scan quality & printing pages", scan_quality)

    def finder_languages():                            # Phase 61
        import re as _re
        from udp import finder as fd
        from udp import scanner
        for name in ("GetProp", "NearestDpi", "UseDpi"):   # (what these print would become part of their answer)
            body = _re.search(r"function " + name + r"\b.*?(?=\nfunction |\ntry \{)", scanner.SCRIPT, _re.S).group(0)
            if "Write-Output" in "\n".join(ln.split("#")[0] for ln in body.splitlines()):
                raise RuntimeError(f"the scanner script's {name} prints inside its answer")
        if fd.language_name(["ben", "san"]) != "Bengali, Sanskrit":
            raise RuntimeError("languages aren't read right")
        if fd.match_detail("bhagavad gita", "Song of the Lord", about="the Bhagavad Gita explained")[1] < fd.WEAK:
            raise RuntimeError("words in a description don't count")
        return f"{len(fd.LANGUAGE_CHOICES)} languages to choose; descriptions searched; scanner script checked"
    check("find files languages & scanner script", finder_languages)

    def info_hash_links():                             # Phase 62
        from udp.utils import extract_urls
        h = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"
        if extract_urls(h) != [f"magnet:?xt=urn:btih:{h}"] or extract_urls(f"commit {h}"):
            raise RuntimeError("info hashes aren't read right")
        from udp.engine import torrent_engine
        return f"a bare info hash becomes a magnet link; DHT entry points: {len(torrent_engine.DHT_ROUTERS.split(','))}"
    check("info-hash links", info_hash_links)

    def keys_and_tips():                               # Phase 63
        from udp import app_keys as ak
        from udp import player_keys as pk
        if len({a for a, *_ in ak.ACTIONS}) != len(ak.ACTIONS):
            raise RuntimeError("a shortcut is listed twice")
        changed = len(getattr(win.s, "app_keys", {}) or {}) + len(getattr(win.s, "player_keys", {}) or {})
        return (f"{len(ak.ACTIONS) + len(pk.ACTIONS)} shortcuts in {len(ak.AREAS) + 1} places "
                f"({sum(1 for a in ak.ACTIONS if a[4]) + len(pk.ACTIONS)} changeable, {changed} changed by you)")
    check("keys & tips", keys_and_tips)

    def player_and_reader_extras():                    # Phase 64
        import tempfile
        from udp import player_memory as pm
        from udp import reader_formats as rf
        m = pm.PlayerMemory(os.path.join(tempfile.mkdtemp(), "m.json"))
        m.remember("x.mkv", 300, 3000)
        if m.resume_pos("x.mkv") != 300:
            raise RuntimeError("the Player doesn't remember where it stopped")
        dj = rf.djvulibre("ddjvu")
        return ("continue where you stopped, A-B loop, bookmarks; Word files built in; DjVu: " +
                ("DjVuLibre found" if dj else "needs the free DjVuLibre (the Library offers it)"))
    check("player & reader extras", player_and_reader_extras)

    def pdf_extras():                                   # Phase 65: booklet, forms, signatures, batch
        import tempfile
        import pymupdf
        from udp import pdf_batch, pdf_forms, pdf_sign, pdf_tools
        tmp = tempfile.mkdtemp(prefix="udp_selftest_")
        try:
            d = pymupdf.open()
            for i in range(5):
                d.new_page().insert_text((72, 72), f"Name: ____________  {i + 1}")
            src = os.path.join(tmp, "s.pdf")
            d.save(src)
            assert pdf_tools.booklet_sides(list(range(5)))[0] == [None, 0]
            _o, sheets = pdf_tools.make_booklet(src, os.path.join(tmp, "b.pdf"))
            assert sheets == 2
            assert pdf_forms.find_blanks(pymupdf.open(src))
            assert pdf_batch.plan([tmp], "numbers", os.path.join(tmp, "out"))
            sig = "pyHanko ready" if pdf_sign.available() else "signatures need pyHanko (run setup.bat)"
            return f"booklets, forms, batch ok; {sig}"
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
    check("PDF extras", pdf_extras)

    def video_extras():                                 # Phase 66: burned-in subtitles, click rings
        from udp import vsubs
        ass = vsubs.clicks_ass([(0.5, 10, 10, "left")], 100, 100)
        assert "Dialogue:" in ass and "\\p1" in ass
        assert "Dialogue:" in vsubs.srt_to_ass("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
        return ("subtitles can be burned in (libass)" if vsubs.can_burn() else
                "this FFmpeg has no libass – run setup.bat for the full FFmpeg") + "; click rings ready"
    check("video extras", video_extras)
    from udp.tools import ffmpeg_exe, ffprobe_exe
    check("ffmpeg", lambda: ffmpeg_exe() or (_ for _ in ()).throw(RuntimeError("not found")))
    check("ffprobe", lambda: ffprobe_exe() or "missing (optional)")
    def browser_link():
        from udp import ipc, native_host
        pong = ipc.request({"cmd": "ping"}, timeout=5)
        if not pong or pong.get("app") != APP_ID:
            raise RuntimeError("the private channel doesn't answer")
        native_host.manifests(paths.data_dir() / "native")
        return "private channel ok; " + (f"HTTP port {server.port} on" if server.httpd else "HTTP port off")
    check("browser link", browser_link)

    def workflows():
        import tempfile
        from udp import cli, dlna, ipc, rules  # noqa: F401
        lst = ipc.request({"cmd": "list", "_trusted": True}, timeout=5)
        if not lst or "downloads" not in lst:
            raise RuntimeError("the command line doesn't get an answer")
        srv = dlna.MediaServer(tempfile.gettempdir(), port=0)
        assert "MediaServer:1" in srv.description() and "Browse" in srv.scpd("ContentDirectory")
        from udp.busy import busy_reason
        busy_reason(win.s)
        return (f"command line ok ({len(lst['downloads'])} downloads); DLNA ready; "
                f"automation API {'on' if server.api_token() else 'off'}; "
                f"{len(win.s.folder_rules)} folder / {len(win.s.convert_rules)} convert rule(s); "
                f"{len(win.s.queues)} named queue(s)")
    check("download workflows", workflows)

    def window_layout():
        lm = win.layouts
        lm.detach("downloads", "window", show=False)
        lm.detach("downloads", "panel", show=False)
        lm.attach("downloads")
        if lm.mode or win.pages["downloads"].window() is not win:
            raise RuntimeError("a page didn't come back into the main window")
        return f"own windows, panels and picture-in-picture ready; layout {'remembered' if win.s.remember_layout else 'not remembered'}"
    check("window layout", window_layout)

    def player():
        pl = win.page("player")
        if not pl.engine.full:
            from udp import mpv_setup
            return "WARNING basic engine – run setup.bat (or the Player's 'Get full player engine' button). " + \
                mpv_setup.load_error()[:120]
        pl.engine.ensure()
        protos = pl.engine._get("protocol-list", [])
        discs = ", ".join(n for n, k in (("DVD", "dvd"), ("Blu-ray", "bd"), ("RTSP", "rtsp"), ("MMS", "mmsh"))
                          if k in protos)
        return f"mpv {pl.engine.version}; {discs}"
    check("player engine", player)
    check("chromecast", lambda: __import__("pychromecast") and "pychromecast")

    def keys_tv():
        from udp import iptv, player_keys
        pl = win.page("player")
        b = player_keys.mpv_bindings(pl.keys)
        chans, _h = iptv.parse_m3u('#EXTM3U\n#EXTINF:-1 group-title="News",Test\nhttp://x/1.m3u8\n')
        assert chans and pl.tv is not None and b.get("SPACE") == "play_pause"
        return f"{len(pl.keys)} key actions, TV tab ready ({len(win.s.iptv_sources)} source(s))"
    check("player keys & TV", keys_tv)

    def pdf():
        import io
        import pymupdf
        from docx import Document
        from pptx import Presentation
        import openpyxl  # noqa: F401
        import pdf2docx  # noqa: F401
        Document().save(io.BytesIO())                    # the Word template is bundled
        Presentation().save(io.BytesIO())                # the PowerPoint template is bundled
        d = pymupdf.open()
        d.new_page().insert_htmlbox(pymupdf.Rect(10, 10, 200, 60), "<p>test</p>")
        return "Word, Excel, PowerPoint export ready"
    check("pdf tools", pdf)

    def pdf_helpers():
        from udp import ocr, pdf_convert
        langs = sorted(ocr.installed_languages())
        return (f"OCR languages: {', '.join(langs) or 'none yet (downloaded on first use)'}; "
                f"web pages via {os.path.basename(pdf_convert.browser_exe() or '') or 'NOT FOUND'}; "
                f"Office files via {pdf_convert.office_app() or 'NOT FOUND (install LibreOffice)'}")
    check("pdf helpers", pdf_helpers)

    def pdf_helper_process():
        import tempfile
        from udp import pdf_jobs
        out = os.path.join(tempfile.mkdtemp(), "helper.pdf")
        pdf_jobs.run("selftest", out=out, timeout=60)
        return "helper process works" if os.path.exists(out) else (_ for _ in ()).throw(RuntimeError("no output"))
    check("pdf helper process", pdf_helper_process)

    def handwriting_engine():
        from udp import handwriting as hw
        if not hw.available():
            return "WARNING not installed (optional) - run setup.bat again for handwriting OCR"
        import cv2
        import numpy as np
        img = np.full((90, 460, 3), 255, np.uint8)
        cv2.putText(img, "hello world", (12, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 3)
        lines, _turn = hw.recognise(img)
        text = " ".join(ln.text for ln in lines)
        if "hello" not in text.lower():
            raise RuntimeError(f"read {text!r}")
        return f"read {text!r}; " + ("dictionary check on" if hw._spell() else "WARNING no dictionary")
    check("handwriting engine", handwriting_engine)

    def ai_reader():
        from udp import vlm
        have = vlm.installed_models()
        if not have:
            return "not downloaded (optional – PDF Tools > OCR > AI reader settings)"
        return ("engine ready" if vlm.runtime_ready() else "WARNING engine missing") + "; models: " + ", ".join(have)
    check("AI handwriting reader", ai_reader)

    def this_pc():                                   # Phase 77
        from udp import hardware
        return hardware.summary(hardware.detect(gpus=False)) or "WARNING not known"
    check("this PC", this_pc)

    def crash_notes():
        from udp import crash
        d = crash.crash_dir()
        if not (d / "running.json").exists():
            raise RuntimeError("the running marker is missing")
        return f"{len(crash.reports())} report(s) kept"
    check("crash reports", crash_notes)

    check("saved passwords encrypted", lambda: __import__("udp.secret_store", fromlist=["x"]).works())
    out = paths.data_dir() / "selftest.txt"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    win.quit_app()
    return 0 if all(not v.startswith("FAILED") for v in report.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
