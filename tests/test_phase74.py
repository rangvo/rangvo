"""Phase 74: feature packs (presets, custom ticks, pages of packs not chosen leave the sidebar, adding a pack when a
file needs it, the installer's choice), shared engines (a versioned store: tested builds only, update, roll back,
the bin\\ copy of older setups), the update rule (Automatically / Tell me first / Only when I ask; online once a
day), heavy work in the helper process (engine installs, speech to text) and the disk-use list."""
import hashlib
import io
import os
import re
import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from udp import config, engines, packs

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ the pack catalogue
def test_every_page_belongs_to_a_pack_and_presets_are_sound():
    from udp.gui.main_window import NAV
    keys = [k for _g, items in NAV for k, *_ in items]
    for k in keys:
        assert packs.pack_of_page(k), k                     # every sidebar page is in at least one pack
    assert {pg for p in packs.PACKS for pg in p.pages} <= set(keys)
    for _key, (_name, members) in packs.PRESETS.items():
        assert "core" in members and set(members) <= set(packs.ALL)
    assert set(packs.PRESETS["everything"][1]) == set(packs.ALL)
    for p in packs.PACKS:                                   # engines named by packs exist
        assert set(p.engines) | set(p.optional_engines) <= set(engines.ENGINES), p.id
    s = config.Settings()
    assert packs.chosen(s) == packs.ALL          # nothing chosen = everything (nobody upgrading loses a page)
    s.packs = ["pdf", "reader"]
    assert packs.chosen(s) == ["core", "reader", "pdf"] and packs.preset_of(packs.chosen(s)) == "reader_pdf"
    assert not packs.page_shown(s, "downloads") and packs.page_shown(s, "pdf") and packs.page_shown(s, "library")
    s.packs = ["converter"]
    assert packs.page_shown(s, "video") and not packs.page_shown(s, "player")   # (video: converter or editor)
    assert packs.pack_for("pdf:ocr") == "pdf" and packs.pack_for("edit") == "editor" and packs.pack_for("x") == ""
    assert packs.preset_of(["core", "downloader"]) == "custom"


def test_requirements_cover_every_pack_package():
    """The pip names the packs install are the app's own requirements (nothing new or unpinned sneaks in)."""
    req = (ROOT / "requirements.txt").read_text() + (ROOT / "requirements-handwriting.txt").read_text()
    names = {re.split(r"[<>=;\s]", ln.strip())[0].lower() for ln in req.splitlines() if ln.strip()
             and not ln.startswith(("#", "-"))}
    for p in packs.PACKS:
        for d in (*p.pip, *p.optional_pip):
            n = re.split(r"[<>=;\s]", d)[0].lower()
            assert n in names or n == "python-pkcs11", (p.id, n)   # (pkcs11: setup.bat's optional extra)


def test_first_start_and_the_installers_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(packs, "app_root", lambda: tmp_path)
    s = config.Settings()
    assert packs.first_start(s, settings_existed=True) is False and s.packs_asked and s.packs == []   # upgrading
    s = config.Settings()
    assert packs.first_start(s, settings_existed=False) is True                 # a fresh install: ask
    (tmp_path / "packs.ini").write_text("[packs]\ncore = 1\nreader = 1\npdf = 1\n", encoding="utf-8")
    s = config.Settings()
    assert packs.first_start(s, settings_existed=False) is False
    assert s.packs == ["core", "reader", "pdf"] and s.packs_asked
    assert not (tmp_path / "packs.ini").exists() and (tmp_path / "packs.ini.applied").exists()
    (tmp_path / "packs.ini").write_text("[packs]\n" + "".join(f"{p} = 1\n" for p in packs.ALL), encoding="utf-8")
    assert packs.first_start(s, settings_existed=True) is False and s.packs == []   # a re-run installer: everything
    iss = (ROOT / "installer" / "UniversalDownloaderPro.iss").read_text(encoding="utf-8")
    from udp import extra_tab
    own = extra_tab.tab().PACK["id"] if extra_tab.tab() else ""           # (31 Dec 2026: a page only the owner's copy has – not in the installer)
    for p in [p for p in packs.ALL if p != own]:            # the installer writes a key for every pack
        assert f'Key: "{p}"' in iss and (p == "core" or f"Components: {p}" in iss), p
    for t in ("everything", "readerpdf", "media", "creator", "custom"):
        assert f'Name: "{t}"' in iss


# ------------------------------------------------------------------ the engine store
FFMPEG = engines._exe("ffmpeg")                    # (Phase 132: "ffmpeg.exe" on Windows – the test knew only Linux' name)


def _zip(files: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return b.getvalue()


@pytest.fixture
def store(tmp_path, monkeypatch):
    """An app folder of its own and two fake FFmpeg builds (file:// addresses, real SHA-256 checks)."""
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setattr(engines, "app_root", lambda: root)
    monkeypatch.setenv("UDP_ENGINE_ANY_OS", "1")
    builds = []
    for v in ("1.0", "2.0"):
        data = _zip({f"ffmpeg-{v}/bin/ffmpeg": f"#!/bin/sh\necho ffmpeg version {v}-test\n",
                     f"ffmpeg-{v}/bin/ffprobe": "#!/bin/sh\n", f"ffmpeg-{v}/LICENSE": "licence"})
        f = tmp_path / f"ff{v}.zip"
        f.write_bytes(data)
        builds.append(engines.Build(v, f.as_uri(), hashlib.sha256(data).hexdigest(), "zip",
                                    (("ffmpeg", engines._exe("ffmpeg")), ("ffprobe", engines._exe("ffprobe")),
                                     ("LICENSE", "FFmpeg-LICENSE.txt")),
                                    platform="any"))
    monkeypatch.setitem(engines.BUILDS, "ffmpeg", builds[:1])
    yield root, builds
    engines.refresh()


def test_install_update_and_roll_back(store, monkeypatch):
    root, builds = store
    from udp import tools
    assert engines.current_version("ffmpeg") == ""
    seen = []
    msg = engines.install("ffmpeg", progress=seen.append)
    assert "1.0 installed" in msg and seen and seen[-1] == 1.0
    assert engines.current_version("ffmpeg") == "1.0"
    engines.refresh()
    assert tools.ffmpeg_exe() == str(root / "engines" / "ffmpeg" / "1.0" / FFMPEG)   # the store comes first
    assert (root / "engines" / "ffmpeg" / "1.0" / "FFmpeg-LICENSE.txt").exists()       # (the GPL wants it along)
    monkeypatch.setitem(engines.BUILDS, "ffmpeg", builds)                             # a newer tested build arrives
    st = engines.status("ffmpeg")
    assert st.can_update and st.newest == "2.0" and not st.can_roll_back
    assert engines.offline_updates() == ["ffmpeg"]
    with monkeypatch.context() as m:                                                  # (31 Dec 2026: an older one is never called "newer")
        m.setattr(engines, "_shown", lambda _e, _v: "9.0.2")
        assert not engines.status("ffmpeg").can_update and engines.offline_updates() == []
    engines.install("ffmpeg")
    st = engines.status("ffmpeg")
    assert st.version == "2.0" and st.can_roll_back and st.previous == "1.0" and not st.can_update
    assert engines.roll_back("ffmpeg").startswith("FFmpeg: back to 1.0")
    engines.refresh()
    assert engines.current_version("ffmpeg") == "1.0" and tools.ffmpeg_exe().endswith(os.path.join("1.0", FFMPEG))
    assert engines.state("ffmpeg")["previous"] == "2.0"                               # (and forward again)
    assert engines.install("ffmpeg", "1.0").endswith("already in use.")


def test_only_the_tested_build_is_installed(store, monkeypatch):
    root, builds = store
    bad = engines.Build("1.0", builds[1].url, builds[0].sha256, "zip", builds[0].files, platform="any")
    monkeypatch.setitem(engines.BUILDS, "ffmpeg", [bad])                     # the file isn't the tested one
    with pytest.raises(engines.EngineError, match="SHA-256"):
        engines.install("ffmpeg")
    assert engines.current_version("ffmpeg") == "" and not (root / "engines" / "ffmpeg" / "1.0").exists()
    assert not [p for p in (root / "engines" / "ffmpeg").iterdir() if p.name.startswith(".part")]
    with pytest.raises(engines.EngineError, match="isn't a tested build"):
        engines.install("ffmpeg", "9.9")


def test_the_copy_setup_put_in_bin_counts_and_old_versions_are_pruned(store, monkeypatch):
    root, builds = store
    (root / "bin").mkdir()
    (root / "bin" / FFMPEG).write_text("#!/bin/sh\necho ffmpeg version 0.5-old\n")
    os.chmod(root / "bin" / FFMPEG, 0o755)
    assert engines.current_version("ffmpeg") == "bin" and engines.versions("ffmpeg") == ["bin"]
    assert engines.engine_file("ffmpeg", FFMPEG) == root / "bin" / FFMPEG
    engines.install("ffmpeg")
    assert engines.state("ffmpeg") ["previous"] == "bin"
    engines.roll_back("ffmpeg")
    assert engines.current_version("ffmpeg") == "bin"                                  # back to the setup's copy
    monkeypatch.setitem(engines.BUILDS, "ffmpeg", builds)
    engines.install("ffmpeg", "2.0")                                                  # current 2.0, previous bin
    engines.install("ffmpeg", "1.0")                                                  # current 1.0, previous 2.0
    kept = sorted(p.name for p in (root / "engines" / "ffmpeg").iterdir() if p.is_dir())
    assert kept == ["1.0", "2.0"]
    freed, problems = engines.remove("ffmpeg")
    assert freed > 0 and not problems and engines.current_version("ffmpeg") == "" and \
        not (root / "bin" / FFMPEG).exists()


def test_engine_installs_run_in_the_helper_process():
    from udp import pdf_jobs
    assert pdf_jobs.JOBS["engine_install"] == "udp.engines:install_job" and "engine_install" in pdf_jobs.WITH_PROGRESS
    from udp.pdf_tools import PdfError
    with pytest.raises(PdfError):                     # (a real helper process answers – here with the error)
        pdf_jobs.run("engine_install", engine="no-such-engine", timeout=120)


# ------------------------------------------------------------------ yt-dlp / gallery-dl: remember, roll back
def test_python_engines_remember_the_version_before_an_update(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "app_root", lambda: tmp_path)
    vers = iter(["2026.01.01", "2026.02.02"])
    monkeypatch.setattr(engines, "_py_version", lambda e: next(vers))
    from udp.engine import media_engine
    monkeypatch.setattr(media_engine, "update_ytdlp", lambda: (True, "yt-dlp updated"))
    ok, _m = engines.py_update("ytdlp")
    assert ok and engines.state("ytdlp") == {**engines.state("ytdlp"), "previous": "2026.01.01",
                                             "current": "2026.02.02"}
    ran = []

    class R:
        returncode = 0
        stdout = stderr = ""
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: ran.append(cmd) or R())
    assert "back to 2026.01.01" in engines.roll_back("ytdlp")
    assert ran and ran[-1][-1] == "yt-dlp==2026.01.01" and ran[-1][1:4] == ["-m", "pip", "install"]
    assert engines.state("ytdlp")["current"] == "2026.01.01"


def test_the_update_rule(monkeypatch):
    s = config.Settings()
    calls = []
    monkeypatch.setattr(engines, "offline_updates", lambda: [])
    monkeypatch.setattr(engines, "online_updates", lambda timeout=15: calls.append(1) or {"ytdlp": "2099.1.1"})
    s.engine_updates = "manual"
    assert engines.due(s) == {} and not calls                       # only when I ask: nothing is checked
    s.engine_updates = "notify"
    assert engines.due(s, now=1_000_000.0) == {"ytdlp": "2099.1.1"} and s.engine_checked_at == 1_000_000.0
    assert engines.due(s, now=1_000_000.0 + 3600) == {} and len(calls) == 1       # (online once a day)
    assert engines.due(s, now=1_000_000.0 + 25 * 3600) and len(calls) == 2
    assert engines._newer("2026.10.26", "2026.9.1") and not engines._newer("1.2", "1.10")


# ------------------------------------------------------------------ speech to text in the helper
def test_speech_to_text_runs_in_the_helper(monkeypatch):
    import numpy as np

    from udp import pdf_jobs, vsmart
    monkeypatch.setattr(vsmart, "available", lambda: True)
    monkeypatch.setattr(vsmart, "have_model", lambda k: True)
    monkeypatch.setattr(vsmart, "load_model", lambda k: pytest.fail("the model must not load in the app"))
    got = {}

    def fake_run(job, progress=None, stop=None, **kw):
        got.update(kw, job=job)
        assert np.load(kw["audio_path"]).shape == (16000,)
        progress(0.5)
        return [[{"start": 0.0, "end": 1.0, "text": "hello", "words": [[0.0, 1.0, " hello"]]}], "en"]
    monkeypatch.setattr(pdf_jobs, "run", fake_run)
    seen = []
    segs, lang = vsmart.transcribe(np.zeros(16000, np.float32), "base", progress=seen.append)
    assert got["job"] == "transcribe" and got["key"] == "base" and lang == "en" and seen == [0.5]
    assert segs[0]["words"] == [(0.0, 1.0, " hello")]                    # (tuples, as the editor expects)
    assert not os.path.exists(got["audio_path"])                       # (the sound file is gone)

    def stopped(*a, **k):
        raise InterruptedError("Stopped")
    monkeypatch.setattr(pdf_jobs, "run", stopped)
    with pytest.raises(vsmart.Stopped):
        vsmart.transcribe(np.zeros(160, np.float32), "base")
    assert pdf_jobs.JOBS["transcribe"] == "udp.vsmart:transcribe_job"


# ------------------------------------------------------------------ the window
def _window(tmp_path, s):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    db = Database(str(tmp_path / "x.db"))
    win = MainWindow(DownloadManager(s, db), ConverterQueue(s, db), Bridge())
    return win, db


def test_pages_of_packs_not_chosen_leave_the_sidebar(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMessageBox
    s = config.Settings()
    s.download_dir = str(tmp_path)
    s.packs = ["reader", "pdf"]
    s.remember_layout = False
    win, db = _window(tmp_path, s)
    win.show()
    pump(app, 0.3)
    hidden = {k for k, it in win.nav_items.items() if it.isHidden()}
    assert hidden == set(win._keys()) - {"pdf", "library"}
    heads = {win.nav.item(i).data(Qt.UserRole + 1): win.nav.item(i).isHidden() for i in range(win.nav.count())   # (Phase 99: folded in PDF Tools the heading shows no text)
             if not win.nav.item(i).data(Qt.UserRole)}
    assert heads["DOWNLOAD"] and heads.get("RECORD", True) and not heads["WATCH & READ"] and not heads["CONVERT & EDIT"]
    assert win.current_page() == "pdf"                               # (the first page shown)
    # 30 Dec 2026, the owner: "a tool that is switched off hides its page, not its function … the side menu never changes unless
    # he changes it himself" – before, a question added the pack to the menu for good
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.No)
    song = tmp_path / "a.mp3"
    song.write_bytes(b"ID3")
    shown = []
    monkeypatch.setattr(win, "page", lambda k, _p=win.page: shown.append(k) or _p(k) if k != "player" else
                        type("P", (), {"add": lambda self, x: shown.append(x)})())
    win.open_file_in_app(str(song))                                  # a song plays, the Player stays out of the menu
    assert not asked and "player" not in packs.chosen(s) and win.nav_items["player"].isHidden()
    assert [str(song)] in shown
    s.packs = []                                                     # everything again
    win.apply_packs()
    assert not any(it.isHidden() for it in win.nav_items.values())
    win._quitting = True
    win.hide()
    db.close()


def test_features_page(app, tmp_path):  # noqa: F811
    from udp.gui.features_page import FeaturesDialog, FeaturesPage
    from udp.gui.settings_dialog import SettingsDialog
    s = config.Settings()
    page = FeaturesPage(s)
    page.show()
    for _ in range(200):
        pump(app, 0.05)
        if page.items["core"].text(2) and page.engines_tree.topLevelItemCount():
            break
    assert page.items["core"].checkState(0) == Qt.Checked and not (page.items["core"].flags() & Qt.ItemIsEnabled)
    assert page.preset.currentData() == "everything"
    assert all(page.items[p].text(2) for p in packs.ALL)             # every pack says what it needs
    assert page.engines_tree.topLevelItemCount() == len(engines.ENGINES)
    assert page.disk.topLevelItemCount() >= len(packs.PACKS)
    page.preset.setCurrentIndex(page.preset.findData("media"))
    page._preset_picked(0)
    assert s.packs == ["core", "downloader", "player", "converter"] and s.packs_asked
    page.items["downloader"].setCheckState(0, Qt.Unchecked)
    assert s.packs == ["core", "player", "converter"] and page.preset.currentData() == "custom"
    rows = {page.engines_tree.topLevelItem(i).data(0, Qt.UserRole): page.engines_tree.topLevelItem(i)
            for i in range(page.engines_tree.topLevelItemCount())}
    rows["ffmpeg"].setSelected(True)                                 # FFmpeg is needed by the Converter: no Remove
    assert not page.e_rm.isEnabled() and "Converter" in page.e_rm.toolTip()
    for p in packs.ALL:
        page.items[p].setCheckState(0, Qt.Checked)
    assert s.packs == []                                             # all ticked = everything
    page.close()
    dlg = FeaturesDialog(config.Settings())
    assert dlg.page.engines_tree is None and dlg.ok.text() == "Start"
    dlg.close()
    sd = SettingsDialog(config.Settings())
    names = [sd.sections.tabText(i) for i in range(sd.sections.count())]
    assert names.index("Features & engines") == names.index("Updates & health") - 1
    sd.close()
