"""Phase 77: the new name (Rangvo – shown everywhere, the internal identity kept), the first-run hardware check, crash
reports and the report for the developer (on this PC only), the start time, the winget manifests, the licence
notices, PRIVACY / TESTERS and the Preview's About box."""
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from udp import APP_ID, APP_NAME, OLD_NAME, RELEASE, __version__, crash, hardware

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ the name
def test_the_name_is_rangvo_and_the_internal_identity_stays():
    assert APP_NAME == "Rangvo" and OLD_NAME == "Universal Downloader Pro" and RELEASE.endswith(" Preview")
    assert APP_ID == "UniversalDownloaderPro"                           # single instance, taskbar, data folders
    assert __version__.startswith("2.")                                # (2.39.0 in Phase 77)
    iss = (ROOT / "installer" / "UniversalDownloaderPro.iss").read_text(encoding="utf-8")
    assert '#define AppName "Rangvo"' in iss and '#define AppVersion "' + __version__ + '"' in iss
    assert "AppId={{6B8E2A41-3C55-4E8B-9D3A-0F5C2B7D9E11}" in iss                    # (an upgrade, not a 2nd app)
    # (7 Dec 2026, the owner: the program file and its folder are Rangvo too – the old file removed on update)
    assert '#define AppExe "Rangvo.exe"' in iss and "UsePreviousGroup=no" in iss
    assert 'Name: "{app}\\UniversalDownloaderPro.exe"' in iss and 'Source: "..\\dist\\Rangvo\\*"' in iss
    assert "Rangvo-Setup-{#AppVersion}" in iss and "Universal Downloader Pro.lnk" in iss    # (old shortcut removed)
    # the Windows-protected passwords keep their old label, or saved passwords couldn't be read any more
    assert '"Universal Downloader Pro"' in (ROOT / "udp" / "secret_store.py").read_text(encoding="utf-8")


def test_no_user_facing_text_still_says_the_old_name():
    allowed = {"udp/secret_store.py", "udp/__init__.py"}                 # (the DPAPI label; OLD_NAME for the old Downloads folder)
    hits = []
    for p in list((ROOT / "udp").rglob("*.py")) + list(ROOT.glob("browser_extension*/**/*")) + \
            [ROOT / "main.py", ROOT / "setup.bat", ROOT / "build_exe.bat", ROOT / "udp.bat"]:
        if not p.is_file() or p.suffix in (".pyc", ".png", ".ico", ".svg"):
            continue
        r = p.relative_to(ROOT).as_posix()
        if r in allowed:
            continue
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            # (2.42.2: also the name split over two lines or tags – "<b>Universal</b><br><b>Downloader Pro</b>" in
            # the sidebar slipped past the whole-name check)
            if ("Universal Downloader Pro" in ln or "Downloader Pro" in ln) and "formerly" not in ln and \
                    "until Phase 77" not in ln:
                hits.append(f"{r}: {ln.strip()[:90]}")
    assert not hits, hits


def test_the_browser_extensions_say_rangvo():
    for folder in ("browser_extension", "browser_extension_firefox"):
        mf = ROOT / folder / "manifest.json"
        if mf.exists():
            m = json.loads(mf.read_text(encoding="utf-8"))
            assert "Rangvo" in m["name"] and "Rangvo" in m.get("action", m.get("browser_action", {})) \
                .get("default_title", "Rangvo")


# ------------------------------------------------------------------ hardware
def test_the_advice_follows_the_pc():
    small = hardware.PC(ram_gb=3.2, cores=2, avx2=False, free_gb=3.0, screen=(1024, 600))
    tips, preset = hardware.advice(small)
    text = " ".join(t for _lv, t in tips)
    assert preset == "reader_pdf"
    assert "3 GB of memory is very little" in text and "2 processor cores" in text and "no AVX2" in text
    assert "Only 3 GB free" in text and "small screen (1024 × 600)" in text
    assert {lv for lv, _t in tips} >= {"warn", "note"}
    mid = hardware.PC(ram_gb=5.8, cores=4, avx2=True, gpus=["Intel(R) UHD Graphics 620"], free_gb=15)
    tips, preset = hardware.advice(mid)
    assert preset == "media" and any("Quick Sync" in t for _lv, t in tips) and any("15 GB free" in t for _lv, t in tips)
    big = hardware.PC(ram_gb=15.8, cores=12, avx2=True, gpus=["NVIDIA GeForce RTX 3060"], free_gb=400)
    tips, preset = hardware.advice(big)
    assert preset == "everything" and all(lv == "ok" for lv, _t in tips)
    assert any("16 GB of memory" in t for _lv, t in tips) and any("NVENC" in t for _lv, t in tips)
    assert hardware.summary(big) == "16 GB memory · 12 cores · AVX2 · NVIDIA GeForce RTX 3060 · 400 GB free"


def test_this_pc_is_read():
    pc = hardware.detect(str(ROOT), gpus=False)
    assert pc.cores >= 1 and pc.ram_gb > 0 and pc.free_gb > 0 and pc.os
    assert "cores" in hardware.summary(pc)


# ------------------------------------------------------------------ crash reports
@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    yield tmp_path
    crash.clean_exit()


def test_a_clean_run_leaves_nothing(data):
    assert crash.check_last_run() is None
    crash.start()
    d = crash.crash_dir()
    assert (d / "running.json").exists() and (d / f"native-{os.getpid()}.txt").exists()
    crash.clean_exit()
    assert not list(d.iterdir())
    assert crash.check_last_run() is None


def test_a_forced_end_and_a_native_crash_are_reported(data):
    d = crash.crash_dir()
    home = os.path.expanduser("~")
    (data / "udp.log").write_text(f"INFO opened {home}{os.sep}Videos{os.sep}a.mp4\n", encoding="utf-8")
    (d / "running.json").write_text(json.dumps({"pid": 1, "started": 1_700_000_000, "version": "2.38.0"}))
    r = crash.check_last_run()                            # no dump: closed by force / power cut
    text = r.read_text(encoding="utf-8")
    assert text.startswith("Rangvo ended without closing normally") and "version 2.38.0" in text
    assert "~" in text and home not in text                    # (the Windows user name isn't in the report)
    assert not crash.was_crash(r) and not (d / "running.json").exists()
    (d / "running.json").write_text("{}")
    (d / "native-1.txt").write_text('Fatal Python error: Segmentation fault\n  File "x.py", line 3 in f\n')
    r2 = crash.check_last_run()
    assert r2 != r and crash.was_crash(r2) and "Segmentation fault" in r2.read_text(encoding="utf-8")
    assert not (d / "native-1.txt").exists()
    assert crash.reports()[0] == r2


def test_a_real_native_crash_is_caught(data):
    """A child process really crashes (faulthandler._sigsegv); the next start finds the stack it left."""
    code = ("import sys; sys.path.insert(0, %r); from udp import crash; crash.start(); "
            "import faulthandler; faulthandler._sigsegv()") % str(ROOT)
    env = dict(os.environ, UDP_DATA_DIR=str(data))
    p = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
    assert p.returncode != 0
    r = crash.check_last_run()
    assert r is not None and crash.was_crash(r)
    assert "Segmentation fault" in r.read_text(encoding="utf-8")


def test_old_reports_are_pruned(data):
    d = crash.crash_dir()
    for i in range(crash.KEEP + 4):
        (d / f"report-2026010{i // 10}-0000{i % 10:02d}.txt").write_text("Rangvo crashed.")
    (d / "running.json").write_text("{}")
    crash.check_last_run()
    assert len(crash.reports()) == crash.KEEP


def test_the_developer_report_leaves_secrets_out(data, tmp_path):
    from udp import config
    s = config.Settings()
    s.gemini_api_key = "AIza-SECRET-123"
    s.webdav_user = "tanmoy.k"
    s.remote_pin = "4321"
    s.proxy = "http://bob:hunter2@10.0.0.1:8080"
    s.download_dir = os.path.join(os.path.expanduser("~"), "Downloads")
    config.save(s)
    (data / "udp.log").write_text("INFO hello\n", encoding="utf-8")
    (crash.crash_dir() / "report-20260101-000000.txt").write_text("Rangvo crashed.\n")
    out = crash.tester_report(str(tmp_path / "out"), "8 GB memory · 4 cores")
    assert Path(out).name.startswith("Rangvo-report-")
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"about.txt", "settings.json", "udp.log", "crash/report-20260101-000000.txt"} <= names
        blob = " ".join(z.read(n).decode("utf-8") for n in names)
        assert "8 GB memory" in z.read("about.txt").decode() and f"Rangvo {__version__}" in z.read("about.txt").decode()
        js = json.loads(z.read("settings.json"))
    assert js["proxy"] == "http://(left out)@10.0.0.1:8080"
    for secret in ("AIza-SECRET-123", "tanmoy.k", "4321", "hunter2"):
        assert secret not in blob
    assert js["gemini_api_key"] == "(left out)" and js["download_dir"].startswith("~")


# ------------------------------------------------------------------ the window
def test_about_shows_the_preview_and_the_privacy_button(app, settings, tmp_path):  # noqa: F811
    from PySide6.QtCore import QTimer

    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    db = Database(tmp_path / "w.db")
    m = DownloadManager(settings, db)
    win = MainWindow(m, ConverterQueue(settings, db), Bridge())
    try:
        seen = {}

        def look():
            box = win._about_box
            seen["text"] = box.text()
            seen["buttons"] = [b.text() for b in box.buttons()]
            box.done(0)
        QTimer.singleShot(200, look)
        win._about()
        assert f"Rangvo {RELEASE}" in seen["text"] and f"build {__version__}" in seen["text"]
        assert "formerly" not in seen["text"] and "Universal Downloader Pro" not in seen["text"]    # (106.1)
        assert seen["buttons"][-1] == "OK"                                    # (OK on the right, the main button)
        assert {"Licences…", "Source code…", "Privacy…"} <= set(seen["buttons"])
        # the notice after the last run: a crash gets a message, a forced end only the status bar
        d = tmp_path / "rep"
        d.mkdir()
        (d / "a.txt").write_text("Rangvo crashed.\n")
        (d / "b.txt").write_text("Rangvo ended without closing normally.\n")
        box = win.last_run_notice(d / "a.txt")
        assert box is not None and "crashed" in box.text()
        assert {"Open the folder"} <= {b.text() for b in box.buttons()}
        assert win.last_run_notice(d / "b.txt") is None
        assert "didn't close normally" in win.statusBar().currentMessage()
    finally:
        win.quit_app()
        m.shutdown()
        pump(app)


def test_health_shows_this_pc_and_makes_the_report(app, data, tmp_path):  # noqa: F811
    from udp import config
    from udp.gui.health_page import HealthPage
    crash.startup_seconds = 1.84
    (crash.crash_dir() / "report-20260101-000000.txt").write_text("Rangvo crashed.\n")
    page = HealthPage(config.Settings())
    page.load_pc()
    page.show_crashes()
    assert wait(app, lambda: "cores" in page.pc_msg.text(), 30)
    assert "1 report(s) kept: 1 crash(es)." in page.crash_msg.text() and "1.8 s" in page.crash_msg.text()
    page.make_report(str(tmp_path / "desk"))
    assert wait(app, lambda: getattr(page, "last_report", None), 30)
    assert os.path.exists(page.last_report) and "nothing was sent" in page.crash_msg.text()
    page.close()
    crash.startup_seconds = None


def test_first_run_shows_this_pc_and_suggests_a_preset(app, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui.features_page import FeaturesDialog
    monkeypatch.setattr(hardware, "detect", lambda *a, **k: hardware.PC(ram_gb=5.9, cores=4, avx2=True, free_gb=50))
    dlg = FeaturesDialog(config.Settings())
    assert wait(app, lambda: "Your PC:</b> 6 GB memory" in dlg.pc_msg.text(), 20)
    assert dlg.suggested == "media" and "Suggested starting point: <b>Media</b>" in dlg.pc_msg.text()
    assert set(dlg.page.ticked()) == {"core", "downloader", "player", "converter"}
    assert dlg.page.preset.currentData() == "media"
    dlg.close()


def test_first_run_keeps_what_you_ticked(app, monkeypatch):  # noqa: F811
    """The suggestion arrives after a moment; a choice made before that is not overwritten."""
    from udp import config, packs
    from udp.gui.features_page import FeaturesDialog
    monkeypatch.setattr(hardware, "detect", lambda *a, **k: hardware.PC(ram_gb=2.9, cores=2))
    dlg = FeaturesDialog(config.Settings())
    dlg.page.preset.setCurrentIndex(dlg.page.preset.findData("creator"))
    dlg.page._preset_picked(0)
    assert wait(app, lambda: dlg.suggested, 20) and dlg.suggested == "reader_pdf"
    assert set(dlg.page.ticked()) == set(packs.PRESETS["creator"][1])
    dlg.close()


# ------------------------------------------------------------------ release files
def test_the_winget_manifests(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_winget_manifest as wm
    exe = tmp_path / "Rangvo-Setup-2.39.0.exe"
    exe.write_bytes(b"MZ" + b"\0" * 1000)
    monkeypatch.setattr(wm, "APP", tmp_path)
    (tmp_path / "udp").mkdir()
    (tmp_path / "udp" / "__init__.py").write_text('__version__ = "2.39.0"\n')
    monkeypatch.setenv("RANGVO_RELEASE_URL", "https://github.com/x/rangvo/releases/download/v2.39.0/setup.exe")
    assert wm.main(["x", str(exe)]) == 0
    out = tmp_path / "dist" / "winget" / "2.39.0"
    files = sorted(p.name for p in out.iterdir())
    assert files == ["Tanmoy.Rangvo.installer.yaml", "Tanmoy.Rangvo.locale.en-US.yaml", "Tanmoy.Rangvo.yaml"]
    inst = (out / "Tanmoy.Rangvo.installer.yaml").read_text()
    import hashlib
    assert hashlib.sha256(exe.read_bytes()).hexdigest().upper() in inst
    assert "InstallerType: inno" in inst and "Scope: user" in inst and "releases/download/v2.39.0" in inst
    assert "{6B8E2A41-3C55-4E8B-9D3A-0F5C2B7D9E11}_is1" in inst
    loc = (out / "Tanmoy.Rangvo.locale.en-US.yaml").read_text()
    assert "PackageName: Rangvo" in loc and "License: AGPL-3.0" in loc
    for f in out.iterdir():
        assert re.search(r"^ManifestVersion: 1\.6\.0$", f.read_text(), re.M)
    assert wm.main(["x", str(tmp_path / "missing.exe")]) == 1


def test_the_licence_notices_name_the_new_parts():
    text = (ROOT / "scripts" / "collect_licenses.py").read_text(encoding="utf-8")
    assert "PaddleOCR" in text and "Apache-2.0" in text and "SYSTRAN" in text


def test_privacy_and_testers_notes_ship_with_the_program():
    priv = (ROOT / "PRIVACY.md").read_text(encoding="utf-8")
    assert "no telemetry" in priv and "Nothing is sent" in priv and "left out" in priv
    assert "TESTERS" in (ROOT / "TESTERS.md").read_text(encoding="utf-8").upper()
    bat = (ROOT / "build_exe.bat").read_text(encoding="utf-8")
    assert "PRIVACY.md" in bat and "TESTERS.md" in bat and "make_winget_manifest.py" in bat
    assert "RANGVO_SIGN_PFX" in bat                                   # (signing only if a certificate is given)


def test_main_writes_the_crash_notes_and_the_start_time():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert src.index("claim_single_instance") < src.index("crash.check_last_run()") < src.index("crash.start()")
    assert src.count("crash.clean_exit()") == 2 and "started in %.2f s" in src


def test_the_default_folder_keeps_an_old_one(tmp_path, monkeypatch):
    from udp import paths
    monkeypatch.setattr(paths.Path, "home", classmethod(lambda cls: tmp_path))
    assert paths.default_download_dir() == tmp_path / "Downloads" / "Rangvo"
    (tmp_path / "Downloads" / "Universal Downloader Pro").mkdir(parents=True)
    assert paths.default_download_dir() == tmp_path / "Downloads" / "Universal Downloader Pro"
    (tmp_path / "Downloads" / "Rangvo").mkdir()
    assert paths.default_download_dir() == tmp_path / "Downloads" / "Rangvo"
