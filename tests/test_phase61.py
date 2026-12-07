"""Phase 61: the scanner script's "op_Multiply" error (a PowerShell function's printed line became part of its
answer) – the real script now runs in the tests against fake scanner objects; test runs never touch the real
settings again (and what they left there is put right); Find Files shows each result's language (as its source
states it, never guessed), can look for books in one language, counts words found in a result's description, and
never shows an older search's results; clean messages instead of silence or tracebacks."""
import os
import shutil
import subprocess
import tempfile

import pytest

from .test_phase34 import app  # noqa: F401  (app: the shared Qt fixture)

HERE = os.path.dirname(os.path.abspath(__file__))


# ================================================================== the scanner script, really run
def _powershell() -> str:
    return os.environ.get("UDP_TEST_PWSH") or shutil.which("pwsh") or shutil.which("powershell") or ""


def _run_wia(env: dict) -> str:
    """udp/scanner.py's own SCRIPT, with tests/wia_fake.ps1 (fake WIA objects) put in front of it."""
    from udp import scanner
    ps = _powershell()
    out = tempfile.mkdtemp(prefix="udp_wia_")
    script = os.path.join(out, "run.ps1")
    with open(script, "w", encoding="utf-8-sig") as fh:
        fh.write(open(os.path.join(HERE, "wia_fake.ps1"), encoding="utf-8").read() + "\n" + scanner.SCRIPT)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("UDP_SCAN_", "UDP_FAKE_"))}
    e.update({"UDP_SCAN_OUTDIR": out, "UDP_SCAN_INTENT": "1", "UDP_SCAN_PASSES": "1", "UDP_SCAN_DEPTH": "0"})
    e.update(env)
    r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
                       capture_output=True, text=True, env=e, timeout=120)
    return (r.stdout or "") + (r.stderr or "")


needs_ps = pytest.mark.skipif(not _powershell(), reason="PowerShell isn't installed here")


@needs_ps
def test_the_scanner_script_runs_in_every_mode():
    # the owner's error: a paper size on the glass at a high resolution → "op_Multiply" on [System.Object[]]
    out = _run_wia({"UDP_SCAN_MODE": "flatbed", "UDP_SCAN_DPI": "2400", "UDP_SCAN_AREAW": "210.0",
                    "UDP_SCAN_AREAH": "297.0"})
    assert "ERROR" not in out and "op_Multiply" not in out, out
    assert "DPI\t2400\t1200" in out                                   # the most this (fake) scanner does
    assert "TRANSFER 1200 9921x14031" in out                          # A4 in pixels at the real resolution
    assert "\t1200" in [ln for ln in out.splitlines() if ln.startswith("PAGE")][0]
    # the whole glass: the scanner's own size at the new resolution (not a 300-dpi area – a quarter of it)
    out = _run_wia({"UDP_SCAN_MODE": "flatbed", "UDP_SCAN_DPI": "1200"})
    assert "TRANSFER 1200 10200x14028" in out, out
    # a range of resolutions with steps
    out = _run_wia({"UDP_SCAN_MODE": "flatbed", "UDP_SCAN_DPI": "1000", "UDP_FAKE_DPIS": "range:100,4800,100"})
    assert "DPI\t1000\t1000" in out and "ERROR" not in out, out
    # the feeder: every sheet, then "empty" is the end, not an error
    out = _run_wia({"UDP_SCAN_MODE": "feeder", "UDP_SCAN_DPI": "300", "UDP_FAKE_PAGES": "3",
                    "UDP_SCAN_AREAW": "210.0", "UDP_SCAN_AREAH": "297.0"})
    assert out.count("PAGE\t") == 3 and "ERROR" not in out, out
    out = _run_wia({"UDP_SCAN_MODE": "feeder", "UDP_SCAN_DPI": "300", "UDP_FAKE_PAGES": "0"})
    assert "EMPTY" in out and "ERROR" not in out, out
    # the scan window: its own 150 dpi replaced by the app's 600, the area drawn kept on paper
    out = _run_wia({"UDP_SCAN_MODE": "dialog", "UDP_SCAN_DPI": "600"})
    assert "DPI\t600\t600" in out and "TRANSFER 600 2400x3600" in out, out
    out = _run_wia({"UDP_SCAN_MODE": "dialog", "UDP_SCAN_DPI": "600", "UDP_FAKE_ITEMS": "fail"})
    assert "PAGE\t" in out and "ERROR" not in out, out                # the plain scan window as before
    out = _run_wia({"UDP_SCAN_MODE": "dialog", "UDP_SCAN_DPI": "600", "UDP_FAKE_ITEMS": "0"})
    assert "CANCELLED" in out
    assert "DEVICE\t{FAKE}\\0000\tFake Scanner 3000" in _run_wia({"UDP_SCAN_MODE": "list"})


@needs_ps
def test_scan_reads_the_real_script_answers(monkeypatch):
    from udp import scanner
    monkeypatch.setattr(scanner, "available", lambda: True)
    monkeypatch.setattr(scanner, "_run_script", lambda args, timeout=0: _run_wia(
        {"UDP_SCAN_" + args[i].lstrip("-").upper(): str(args[i + 1]) for i in range(0, len(args) - 1, 2)}))
    out = tempfile.mkdtemp(prefix="udp_wia_scan_")
    info = {}
    pages = scanner.scan(out, "flatbed", 2400, area="a4", info=info)
    assert len(pages) == 1 and os.path.dirname(pages[0]) == out
    assert info == {"asked": 2400, "dpi": 1200}
    info = {}
    assert len(scanner.scan(out, "feeder", 300, info=info)) == 1 and info["dpi"] == 300


def test_the_script_never_prints_inside_functions_that_answer():
    """A PowerShell function returns everything it writes – the cause of the owner's error. The functions whose
    answers are used must not write anything."""
    import re

    from udp import scanner
    for name in ("GetProp", "NearestDpi", "UseDpi"):
        body = re.search(r"function " + name + r"\b.*?(?=\nfunction |\ntry \{)", scanner.SCRIPT, re.S).group(0)
        code = "\n".join(ln.split("#")[0] for ln in body.splitlines())      # (comments may name it)
        assert "Write-Output" not in code and "Write-Host" not in code, name


# ================================================================== test runs and the real settings
def test_tests_never_use_the_real_app_data_folder():
    d = os.environ.get("UDP_DATA_DIR", "")
    assert d, "conftest must give every test run its own data folder"
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    assert not os.path.normcase(d).startswith(os.path.normcase(os.path.join(appdata, "UniversalDownloaderPro")))


def test_settings_left_by_old_test_runs_are_put_right(tmp_path):
    from udp import config, paths
    win = r"C:\Users\someone\AppData\Local\Temp\pytest-of-A. SOMEONE\pytest-5\test_history_is_kept_only_when0\dl"
    assert paths.is_test_leftover(win) and paths.is_test_leftover("/tmp/pytest-of-root/pytest-292/t0/dl")
    assert not paths.is_test_leftover(r"D:\Books\pytest notes") and not paths.is_test_leftover("")
    config.repaired.clear()
    s = config.Settings.from_dict({"download_dir": win, "pdf_last_dir": win + r"\Scans", "max_retries": 4,
                                   "scan_presets": {"Letters": {"folder": win + r"\Scans", "dpi": 300}},
                                   "finder_history": ["gita", win]})
    assert s.download_dir == str(paths.default_download_dir()) and s.pdf_last_dir == "" and s.max_retries == 4
    assert s.scan_presets == {"Letters": {"folder": "", "dpi": 300}} and s.finder_history == ["gita"]
    assert set(config.repaired) >= {"download_dir", "pdf_last_dir", "scan_presets", "finder_history"}
    config.repaired.clear()
    ok = config.Settings.from_dict({"download_dir": r"D:\My downloads"})
    assert ok.download_dir == r"D:\My downloads" and not config.repaired


def test_downloads_a_test_run_left_in_the_list_are_removed(tmp_path):
    from udp.db import Database
    from udp.models import DownloadItem
    db = Database(str(tmp_path / "udp.db"))
    real = DownloadItem(url="https://example.org/a.pdf", save_dir=r"D:\Books")
    junk = DownloadItem(url="http://127.0.0.1:5/x.bin", save_dir="/tmp/pytest-of-root/pytest-3/test_x0/dl")
    db.save(real)
    db.save(junk)
    assert len(db.load_all()) == 2                                    # (the list itself never drops anything)
    assert db.drop_test_leftovers() == 1                              # (the app does this once when it starts)
    assert [i.id for i in db.load_all()] == [real.id]
    import inspect
    src = open(os.path.join(HERE, "..", "main.py"), encoding="utf-8").read()
    assert "db.drop_test_leftovers()" in src and inspect.signature(db.drop_test_leftovers)


def test_the_window_says_when_settings_were_put_right(app, settings, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui import main_window
    shown = []

    class Bar:
        def showMessage(self, text, ms=0):
            shown.append(text)

    fake = type("W", (), {"s": settings, "statusBar": lambda self: Bar()})()
    monkeypatch.setattr(config, "save", lambda s=None: None)
    config.repaired[:] = ["download_dir"]
    main_window.MainWindow._settings_repaired_note(fake)
    assert shown and "the download folder" in shown[0] and not config.repaired


# ================================================================== Find Files: languages
def test_languages_as_the_sources_state_them():
    from udp import finder as fd
    assert fd.language_name("eng") == "English" and fd.language_name("en-US") == "English"
    assert fd.language_name(["ben", "san"]) == "Bengali, Sanskrit" and fd.language_name("Bangla") == "Bengali"
    assert fd.language_name({"code": "hi", "name": "Hindi"}) == "Hindi" and fd.language_name("und") == ""
    assert fd.language_name(None) == "" and fd.language_name("mul") == "Several languages"
    assert fd.language_name("Klingon") == "Klingon" and fd.language_name("x1") == ""
    f = fd.Found(title="শ্রীমদ্ভগবদ্গীতা", url="https://a.org/x.pdf", name="x.pdf", ext=".pdf", source="Zenodo")
    assert fd.language_shown(f) == "not stated by the source (the title is in Bengali–Assamese script)"
    f.title = "Gita"
    assert fd.language_shown(f) == "not stated by the source" and fd.has_language(f, "English") is None
    f.language = "English, Sanskrit"
    assert fd.has_language(f, "Sanskrit") and fd.has_language(f, "Bengali") is False
    assert fd._abstract({"world": [1], "Hello": [0], "again": [2]}) == "Hello world again"
    assert fd._about("<p>A <b>new</b> translation</p>", ["Hinduism", "Philosophy"]) == \
        "A new translation · Hinduism; Philosophy"


def test_words_in_the_description_and_other_spellings_count():
    from udp import finder as fd
    assert fd.match_detail("bhagavad gita", "Bhagavadgita")[0] == 1.0
    assert fd.match_detail("bhagavadgita", "The Bhagavad Gita for children")[1] == 1.0
    assert fd.match_detail("bhagavad geeta", "Srimad Bhagavad Gita")[1] > 0.9
    score, cover, why = fd.match_detail("bhagavad gita", "Song of the Lord: a commentary",
                                        about="A new translation of the Bhagavad Gita with notes")
    assert cover >= fd.WEAK and "description" in why and score < 0.6     # shown, below the title matches
    assert fd.match_detail("bhagavad gita", "Song of the Lord: a commentary")[1] == 0.0
    assert fd.match_detail("karma yoga", "Hypnotherapy notes", about="sleep and the mind")[1] == 0.0


def _fake_sources(monkeypatch, asked):
    from udp import finder as fd

    def fake_json(self, url, params=None):
        asked.append((url, dict(params) if isinstance(params, dict) else list(params or [])))
        if "api.openalex.org" in url:
            if "language" in str((params or {}).get("select")) and getattr(fake_json, "old", False):
                raise RuntimeError("the service answered 400")
            return {"results": [
                {"id": "https://openalex.org/W1", "display_name": "Bhagavad Gita", "publication_year": 2024,
                 "language": "en", "best_oa_location": {"pdf_url": "https://a.example.org/en.pdf"},
                 "abstract_inverted_index": {"A": [0], "translation": [1]}},
                {"id": "https://openalex.org/W2", "display_name": "ভগবদ্গীতা Bhagavad Gita", "language": "bn",
                 "best_oa_location": {"pdf_url": "https://a.example.org/bn.pdf"}},
                {"id": "https://openalex.org/W3", "display_name": "Bhagavad Gita notes",
                 "best_oa_location": {"pdf_url": "https://a.example.org/none.pdf"}},
                {"id": "https://openalex.org/W4", "display_name": "Song of the Lord", "language": "bn",
                 "abstract_inverted_index": {"Bhagavad": [0], "Gita": [1], "explained": [2]},
                 "best_oa_location": {"pdf_url": "https://a.example.org/song.pdf"}}]}
        if "gutendex.com" in url:
            return {"results": [{"id": 5, "title": "The Bhagavad Gita", "copyright": False, "languages": ["en"],
                                 "subjects": ["Hinduism -- Sacred books"],
                                 "formats": {"application/epub+zip": "https://www.gutenberg.org/ebooks/5.epub"}}]}
        if "archive.org/advancedsearch" in url:
            return {"response": {"docs": []}}
        if "zenodo.org" in url:
            return {"hits": {"hits": [{"metadata": {"title": "Bhagavad Gita.", "language": "eng",
                                                    "description": "<p>The <i>Gita</i> in verse</p>",
                                                    "creators": [{"name": "Lopez"}]},
                                       "links": {"html": "https://zenodo.org/records/1"},
                                       "files": [{"key": "gita.pdf", "size": None,
                                                  "links": {"self": "https://zenodo.org/records/1/files/gita.pdf"}}]}]}}
        raise RuntimeError("unexpected " + url)
    monkeypatch.setattr(fd.Net, "json", fake_json)
    return fake_json


def test_search_shows_and_filters_languages(monkeypatch, settings):
    from udp import finder as fd
    asked = []
    _fake_sources(monkeypatch, asked)
    res = fd.search("bhagavad gita", "ebooks", ["openalex", "gutenberg", "zenodo"], settings)
    by = {f.url: f for f in res.files}
    assert by["https://a.example.org/en.pdf"].language == "English"
    assert by["https://a.example.org/bn.pdf"].language == "Bengali"
    assert by["https://a.example.org/none.pdf"].language == ""
    assert by["https://zenodo.org/records/1/files/gita.pdf"].language == "English"
    assert by["https://zenodo.org/records/1/files/gita.pdf"].about == "The Gita in verse"
    assert by["https://www.gutenberg.org/ebooks/5.epub"].about == "Hinduism -- Sacred books"
    song = by["https://a.example.org/song.pdf"]
    assert song in res.good and "description" in song.why                    # found by what it is about
    assert by["https://a.example.org/en.pdf"].about == "A translation"
    # only Bengali: the services that can are asked for it; English ones left out; "not stated" kept
    asked.clear()
    res = fd.search("bhagavad gita", "ebooks", ["openalex", "gutenberg", "zenodo"], settings, language="Bengali")
    urls = {f.url for f in res.files}
    assert urls == {"https://a.example.org/bn.pdf", "https://a.example.org/none.pdf", "https://a.example.org/song.pdf"}
    assert res.other_language == 3 and res.language == "Bengali"
    oa = next(p for u, p in asked if "openalex" in u)
    assert "language:bn" in oa["filter"]
    assert next(p for u, p in asked if "gutendex" in u)["languages"] == "bn"
    assert "in Bengali (3 in other languages left out, 1 don't state theirs)" in fd.summary(res, len(res.files))
    assert fd.search("x y", "ebooks", ["zenodo"], settings, language="Martian").language == ""   # unknown: any


def test_openalex_without_the_new_fields_still_answers(monkeypatch, settings):
    from udp import finder as fd
    asked = []
    fake = _fake_sources(monkeypatch, asked)
    fake.old = True
    res = fd.search("bhagavad gita", "ebooks", ["openalex"], settings)
    assert res.files and "OpenAlex" not in res.problems
    assert "language" not in [p for u, p in asked if "openalex" in u][-1]["select"]


def test_internet_archive_and_open_library_are_asked_for_the_language(monkeypatch):
    from udp import finder as fd
    asked = []

    def fake_json(self, url, params=None):
        asked.append((url, params))
        if "advancedsearch" in url:
            return {"response": {"docs": [{"identifier": "gita01", "title": "Gita", "language": ["ben"],
                                           "description": "Bengali translation"}]}}
        if "archive.org/metadata" in url:
            return {"metadata": {}, "files": [{"name": "gita01.pdf", "format": "Text PDF", "size": "1000"}]}
        if "openlibrary.org" in url:
            return {"docs": []}
        raise RuntimeError(url)
    monkeypatch.setattr(fd.Net, "json", fake_json)
    net = fd.Net(None)
    net.language = "Bengali"
    got = fd._internet_archive(net, "gita", "ebooks", None, 10)
    assert got[0].language == "Bengali" and got[0].about == "Bengali translation"
    q = dict(asked[0][1])["q"]
    assert "language:(ben OR Bengali)" in q
    fd._open_library(net, "gita", "ebooks", None, 10)
    assert asked[-1][1]["q"].endswith("language:ben") and "language" in asked[-1][1]["fields"]
    net.close()


# ================================================================== Find Files: the page
def _page(settings):
    from udp.db import Database
    from udp.gui.finder_page import FinderPage
    from udp.manager import DownloadManager
    db = Database(os.path.join(tempfile.mkdtemp(), "udp.db"))
    p = FinderPage(DownloadManager(settings, db, autostart_loop=False), settings)
    p.resize(1300, 700)
    return p


def _result(settings):
    from udp import finder as fd
    res = fd.SearchResult(query="bhagavad gita", kind="ebooks")
    res.files = [fd.Found(title="Bhagavad Gita.", url="https://zenodo.org/a.pdf", name="a.pdf", ext=".pdf",
                          source="Zenodo", language="English", about="The Gita in verse", match=1.0, cover=1.0),
                 fd.Found(title="গীতা", url="https://a.example.org/b.pdf", name="b.pdf", ext=".pdf",
                          source="OpenAlex", size=None, author="", year="", licence="", match=0.9, cover=1.0)]
    return res


def test_the_list_and_details_say_what_is_missing(app, settings, monkeypatch):  # noqa: F811
    from udp.gui import finder_page as fp
    monkeypatch.setattr(fp, "run_in_thread", lambda work, done, failed: None)
    p = _page(settings)
    p.res = _result(settings)
    p._fill()
    t = p.table
    assert fp.COLS[fp.C_LANG] == "Language"
    assert t.item(0, fp.C_LANG).text() == "English" and t.item(1, fp.C_LANG).text() == "—"
    assert "Bengali–Assamese script" in t.item(1, fp.C_LANG).toolTip()
    assert t.item(1, fp.C_SIZE).text() == "—" and "doesn't say" in t.item(1, fp.C_SIZE).toolTip()
    t.setCurrentCell(1, fp.C_TITLE)
    f = p.panel.fields
    assert f["Language"].text().startswith("not stated by the source") and f["Author"].text() == "not stated"
    assert f["Licence"].text().startswith("not stated") and f["Year"].text() == "not stated"
    assert "size not stated" in f["Type"].text()
    t.setCurrentCell(0, fp.C_TITLE)
    assert f["Language"].text() == "English" and f["About"].text() == "The Gita in verse"
    p.close()


def test_a_new_search_never_shows_the_old_results(app, settings, monkeypatch):  # noqa: F811
    from udp.gui import finder_page as fp
    calls = []
    monkeypatch.setattr(fp, "run_in_thread", lambda work, done, failed: calls.append((work, done, failed)))
    p = _page(settings)
    p.res = _result(settings)
    p._fill()
    assert p.table.rowCount() == 2
    p.lang.setCurrentIndex(p.lang.findData("Bengali"))
    p._last, p._stop = 0, None
    p.search("upanishad")
    assert p.table.rowCount() == 0 and p.res is None and not p.details_b.isVisible()
    assert p.panel.f is None and settings.finder_language == "Bengali"
    assert "Bengali" in p.status.text()
    calls[-1][2]("the network is down")                       # the search failed: nothing old comes back
    assert p.table.rowCount() == 0 and "Search failed: the network is down" in p.status.text()
    p.close()


def test_a_bad_download_folder_is_said_plainly(app, settings, monkeypatch, tmp_path):  # noqa: F811
    from udp.gui import finder_page as fp
    assert "full folder path" in fp.folder_problem("Books")
    afile = tmp_path / "x.txt"
    afile.write_text("x")
    assert "a file" in fp.folder_problem(str(afile))
    assert fp.folder_problem(str(tmp_path / "new" / "deeper")) == "" and (tmp_path / "new" / "deeper").is_dir()
    started = []
    monkeypatch.setattr(fp, "run_in_thread", lambda work, done, failed: started.append(work.__qualname__))
    p = _page(settings)
    p.res = _result(settings)
    p._fill()
    p.folder.setText(str(afile))
    p.download([p.files[0]])
    assert "Can't save in" in p.status.text() and "a file, not a folder" in p.status.text()
    assert not [w for w in started if "download" in w]               # nothing was checked or downloaded
    p.close()


def test_a_settings_file_that_cant_be_written_doesnt_break_the_page(app, settings, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui import finder_page as fp

    def boom(s=None):
        raise PermissionError("settings.json is locked")
    monkeypatch.setattr(config, "save", boom)
    assert fp._save(settings) is False
    p = _page(settings)
    p.weak.setChecked(not p.weak.isChecked())                     # saves – must not raise
    p.close()


def test_an_unexpected_error_is_said_in_the_status_bar(app):  # noqa: F811
    import importlib.util
    from PySide6.QtWidgets import QMainWindow
    spec = importlib.util.spec_from_file_location("udp_main_for_test", os.path.join(HERE, "..", "main.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    w = QMainWindow()
    w.show()
    m._tell_window(ValueError, ValueError("bad value\n  in a button"))
    assert "Something went wrong (bad value in a button)" in w.statusBar().currentMessage()
    assert "udp.log" in w.statusBar().currentMessage()
    w.close()
