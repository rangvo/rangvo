"""Phase 92 – smooth & safe: pages made in idle time (tabs open at once), the Editor made when needed, freezes
noticed and logged, Find & replace page by page (a long PDF no longer freezes the window), big pictures guarded,
pictures combined one at a time, the Reader's unsaved highlights kept for recovery, the spelling index kept,
and a phone let in only by an "Allow" on the PC."""
import os
import time

import httpx
import pymupdf as fitz
import pytest

from udp.db import Database


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, t):
    end = time.time() + t
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait(app, cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# ------------------------------------------------------------------ tabs at once
@pytest.fixture()
def window(app, settings, tmp_path, monkeypatch):
    from udp.converter import ConverterQueue
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    settings.download_dir = str(tmp_path / "dl")
    db = Database(tmp_path / "x.db")
    m = DownloadManager(settings, db, autostart_loop=False)
    m.stop_queue()
    monkeypatch.delenv("UDP_NO_IDLE_BUILD", raising=False)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    yield w
    if w.idle is not None:
        w.idle.stop()
    if w.remote is not None:
        w.remote.stop()
        w.remote = None
    w._quitting = True
    if w.freeze_watch:
        w.freeze_watch.stop()
    w.close()
    w.deleteLater()
    app.processEvents()


class _Where:
    """Phase 142: if a page is slow, the report says where the time went (the Player: 1.5 and 1.6 s in his runs of 27 and
    28 Dec 2026, 0.08 s before; it can't be repeated in the cloud, where the player's library is missing)."""

    def __enter__(self):
        import collections
        import threading

        from udp.gui.idle_work import stack_of
        self.seen, self.halt = collections.Counter(), threading.Event()
        main = threading.main_thread().ident

        def look():
            while not self.halt.wait(0.03):
                own = []
                for f in reversed(stack_of(main, 60)):
                    if len(own) < 4 and ("udp" in f.filename or "mpv" in f.filename or not own):
                        own.append(f"{f.filename.replace(chr(92), '/').split('/')[-1]}:{f.lineno} {f.name}")
                self.seen[" < ".join(own)] += 1
        self.t = threading.Thread(target=look, daemon=True)
        self.t.start()
        return self

    def __exit__(self, *_a):
        self.halt.set()
        self.t.join(1)

    def text(self, warm) -> str:
        parts = "; ".join(f"{n * 30} ms {w}" for w, n in self.seen.most_common(5))
        return f"Parts still loading: {warm.is_alive()} (loaded {sorted(warm.loaded)}). Where: {parts}"


def test_pages_are_made_in_idle_time_and_then_open_at_once(app, window):
    w = window
    assert "video" not in w.page_widgets and w.idle is not None
    w.idle.last_input = time.monotonic() + 3600                         # (someone is typing: nothing is made)
    w.idle.timer.start(0)
    pump(app, 0.6)
    assert "video" not in w.page_widgets
    w.idle.last_input = 0.0
    assert wait(app, lambda: not w.idle.steps, 90)
    assert {"video", "pdf", "library", "player"} <= set(w.page_widgets)
    assert w.page("video").editor_made                                 # (the Editor too)
    for key in ("video", "pdf", "library", "player"):
        with _Where() as where:
            t = time.monotonic()
            w.show_page(key)
            app.processEvents()
            took = time.monotonic() - t
        assert took < 1.0, f"{key}: {took:.2f} s. {where.text(w.idle.warm)}"                          # (a slow test PC: well under a second)


def test_the_editor_is_made_only_when_needed(app, settings):
    from udp.gui.converter_tab import ConverterTab
    from udp.gui.video_editor import EditorTab, VideoPage
    made = []
    orig = EditorTab.__init__

    def spy(self, *a, **k):
        made.append(1)
        orig(self, *a, **k)
    EditorTab.__init__ = spy
    try:
        from udp.converter import ConverterQueue
        db = Database(":memory:")
        vp = VideoPage(ConverterTab(ConverterQueue(settings, db), settings), settings)
        assert not made and not vp.editor_made and vp.shutdown()          # (nothing to ask about either)
        vp.tabs.setCurrentWidget(vp.editor_box)
        assert made == [1] and vp.editor_made and vp.editor_shown() and vp.editor.parent() is vp.editor_box
        assert vp.prebuild() is False and made == [1]
    finally:
        EditorTab.__init__ = orig


def test_a_frozen_window_is_noticed_and_written_down(app, tmp_path):
    from udp.gui.idle_work import FreezeWatch
    log = tmp_path / "freezes.log"
    fw = FreezeWatch(limit_s=0.6, log_path=log)
    try:
        pump(app, 0.4)

        def stuck_here():
            time.sleep(1.6)                                             # (the window not answering)
        stuck_here()
        pump(app, 0.4)
        assert fw.reported == 1 and "stuck_here" in log.read_text(encoding="utf-8")
        pump(app, 1.2)
        assert fw.reported == 1                                         # (answering again: nothing more)
    finally:
        fw.stop()


# ------------------------------------------------------------------ big files
def _long_pdf(path, pages=60, word_on=(5, 40)):
    d = fitz.open()
    for i in range(pages):
        txt = f"Page {i + 1}. Ordinary words on an ordinary page."
        if i in word_on:
            txt += " The lighthouse stands here."
        d.new_page().insert_text((72, 100), txt, fontsize=12)
    d.save(path)
    return path


def test_find_and_replace_goes_page_by_page_and_skips_pages_without_the_words(tmp_path, monkeypatch):
    from udp import pdf_edit as pe
    doc = fitz.open(_long_pdf(str(tmp_path / "l.pdf")))
    looked = []
    orig = pe.text_blocks
    monkeypatch.setattr(pe, "text_blocks", lambda d, p: (looked.append(p), orig(d, p))[1])
    steps = list(pe.find_replace_steps(doc, "lighthouse", "beacon"))
    assert len(steps) == 60 and steps[-1][1] == 2 and not steps[-1][2]
    assert set(looked) == {5, 40}                                       # (only the pages with the words)
    assert "beacon" in doc[40].get_text() and pe.find_replace(doc, "nothing like this", "x") == (0, [])


def test_find_and_replace_in_the_editor_shows_progress_and_can_stop(app, settings, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QProgressDialog
    from udp.gui.pdf_page import PdfToolsPage
    src = _long_pdf(str(tmp_path / "e.pdf"), pages=30, word_on=tuple(range(30)))
    page = PdfToolsPage(settings)
    page.resize(1366, 768)
    page.show()
    ed = page.show_tool("edit")
    ed.open_path(src)
    pump(app, 0.3)

    def fill(dlg):
        from PySide6.QtWidgets import QLineEdit
        f, n = dlg.findChildren(QLineEdit)[:2]
        f.setText("lighthouse")
        n.setText("beacon")
        return QDialog.Accepted
    monkeypatch.setattr(QDialog, "exec", fill)
    seen = []
    monkeypatch.setattr(QProgressDialog, "wasCanceled", lambda self: (seen.append(self.value()), self.value() >= 10)[1])
    ed._find_replace()
    assert seen and seen[-1] == 10 and "Stopped" in ed.result.msg.text()
    n = sum("beacon" in ed.session.doc[i].get_text() for i in range(30))
    assert n == 10                                                      # (what was done is kept – one undo step)
    ed._undo()
    assert not any("beacon" in ed.session.doc[i].get_text() for i in range(30))
    ed.session.dirty = False


def test_big_pictures_are_refused_with_a_plain_message(monkeypatch, tmp_path):
    from PIL import Image
    from udp import images, memory_guard as mg
    with pytest.raises(mg.NotEnoughMemory, match="megapixels – more than the app works on"):
        mg.check_picture(40_000, 20_000)
    monkeypatch.setattr(mg, "free_mb", lambda: 700)
    with pytest.raises(mg.NotEnoughMemory, match="only 700 MB is free"):
        mg.check_picture(12_000, 9_000, "This photo")
    p = str(tmp_path / "p.jpg")
    Image.new("RGB", (3000, 2000), (200, 100, 50)).save(p)
    monkeypatch.setattr(mg, "free_mb", lambda: 300)
    with pytest.raises(mg.NotEnoughMemory):
        images.open_image(p)
    small = images.open_image(p, draft=(400, 400))                       # (a preview: decoded small – allowed)
    assert small.width <= 1000
    monkeypatch.setattr(mg, "free_mb", lambda: None)                    # (unknown: nothing is refused)
    assert images.open_image(p).size == (3000, 2000)


def test_pictures_are_combined_into_a_pdf_one_at_a_time(tmp_path):
    from PIL import Image
    from udp import images
    paths = []
    for i, size in enumerate([(1200, 800), (800, 1200), (600, 600)]):
        p = str(tmp_path / f"{i}.png")
        Image.new("RGB", size, (40 * i, 100, 150)).save(p)
        paths.append(p)
    o = images.ImageOptions(dpi=100)
    out = images.combine_pdf(paths, o)
    d = fitz.open(out)
    assert d.page_count == 3
    assert [tuple(round(v) for v in pg.rect[2:]) for pg in d] == [(864, 576), (576, 864), (432, 432)]
    assert all(pg.get_images() for pg in d)


# ------------------------------------------------------------------ never lose work
def test_unsaved_highlights_in_the_reader_are_kept_for_recovery(app, settings, tmp_path):
    from udp import recovery
    from udp.gui.library_page import ReaderView
    from udp.library import Library
    for m in recovery.mine():
        recovery.remove(m["key"])
    src = str(tmp_path / "book.pdf")
    d = fitz.open()
    d.new_page().insert_text((72, 100), "Highlight these words please.", fontsize=14)
    d.save(src)
    lib = Library(tmp_path / "l.db")
    r = ReaderView(lib, settings)
    r.show()
    assert r.open_book(lib.add(src))
    assert r._keep_copy() is False and not recovery.mine()              # (nothing unsaved: no copy)
    words = r.canvas.words(0)
    from udp import reader_core as rc
    rc.add_markup_words(r.doc, 0, words[:2], "highlight")
    r._annotated(0)
    assert r._keep_copy() and r._keep_copy() is False                   # (a copy – and not again until changed)
    m = recovery.mine()
    assert len(m) == 1 and m[0]["tool"] == "reader" and m[0]["target"] == src
    assert fitz.open(m[0]["pdf"])[0].annots()                           # (the highlight is in the copy)
    from udp.gui.pdf_page import PdfToolsPage
    PdfToolsPage(settings).autosave()                                   # (PDF Tools leaves the Reader's copy)
    assert len(recovery.mine()) == 1
    r._save()
    assert not recovery.mine()
    r.dirty = False
    r.close()


# ------------------------------------------------------------------ spelling made quick
def test_the_sounds_index_is_kept_and_the_editor_doesnt_start_the_speller(app, settings):
    from PySide6.QtWidgets import QPlainTextEdit
    from udp import spelling
    from udp.gui import spell_ui
    spelling._speller = None
    ed = QPlainTextEdit()
    spell_ui.install(ed)
    pump(app, 0.2)
    assert spelling._speller is None                                    # (an empty editor costs nothing)
    s1 = spelling.Speller()
    assert (spelling.folder() / "sounds-index.json").exists()
    s2 = spelling.Speller()
    assert s1.sounds == s2.sounds and spelling.sound("church") != spelling.sound("shirt")
    spelling._speller = None


# ------------------------------------------------------------------ a phone let in by the PC
@pytest.fixture()
def remote(settings, tmp_path):
    from udp.manager import DownloadManager
    from udp.remote import RemoteServer
    settings.remote_port = 0
    m = DownloadManager(settings, Database(tmp_path / "r.db"), autostart_loop=False)
    m.stop_queue()
    rs = RemoteServer(m, settings)
    asked = []
    rs.on_pair = asked.append
    assert rs.start("127.0.0.1")
    yield rs, asked, f"http://127.0.0.1:{rs.port}"
    rs.stop()


H = {"X-UDP-Remote": "1"}


def test_a_phone_is_let_in_only_when_the_pc_says_allow(remote):
    rs, asked, base = remote
    with httpx.Client(trust_env=False, timeout=5) as cl:
        assert "Ask the PC to allow this phone" in cl.get(base + "/").text
        j = cl.post(base + "/api/pair", json={"name": "Android phone\x07"}, headers=H).json()
        assert j["ok"] and len(j["code"]) == 6 and asked and asked[0]["code"] == j["code"]
        assert asked[0]["name"] == "Android phone" and asked[0]["ip"] == "127.0.0.1"
        st = cl.post(base + "/api/pair-status", json={"id": j["id"]}, headers=H)
        assert st.json()["state"] == "pending" and "set-cookie" not in st.headers
        assert cl.get(base + "/api/items").status_code == 401
        assert rs.answer_pair(j["id"], True)
        st = cl.post(base + "/api/pair-status", json={"id": j["id"]}, headers=H)
        assert st.json()["state"] == "approved" and "udp_session" in st.headers["set-cookie"]
        assert cl.get(base + "/api/items").status_code == 200                     # (in)
    with httpx.Client(trust_env=False, timeout=5) as other:                 # (the answer is given only once)
        st = other.post(base + "/api/pair-status", json={"id": j["id"]}, headers=H)
        assert st.json()["state"] == "expired" and "set-cookie" not in st.headers
    assert rs.answer_pair(j["id"], True) is False


def test_a_no_or_no_answer_lets_nothing_in_and_asking_is_limited(remote, monkeypatch):
    from udp import remote as rm
    rs, asked, base = remote
    ok, r = rs.request_pair("10.0.0.5", "Phone")
    assert ok and rs.answer_pair(r["id"], False)
    assert rs.pair_status(r["id"], "10.0.0.5") == ("denied", "")
    ok, r = rs.request_pair("10.0.0.6", "Phone")
    assert rs.pair_status(r["id"], "10.0.0.7") == ("expired", "")         # (another address can't take it)
    t = time.time()
    monkeypatch.setattr(rm.time, "time", lambda: t + rm.ASK_SECONDS + 1)
    assert rs.pair_status(r["id"], "10.0.0.6") == ("expired", "") and rs.answer_pair(r["id"], True) is False
    monkeypatch.setattr(rm.time, "time", lambda: t)
    for k in range(3):
        assert rs.request_pair(f"10.0.1.{k}", "P")[0]
    ok, why = rs.request_pair("10.0.1.9", "P")
    assert not ok and "waiting" in why                                  # (at most three waiting)
    for a in rs.pending_pairs():
        rs.answer_pair(a["id"], False)
    for _ in range(5):
        assert rs.request_pair("10.0.2.1", "P")[0]                      # (asking again replaces the last ask)
    ok, why = rs.request_pair("10.0.2.1", "P")
    assert not ok and "Too many" in why
    assert len(rs.pending_pairs()) <= 3


def test_the_pc_asks_with_the_phones_code(app, window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    w = window
    w.s.remote_enabled = True
    w.s.remote_port = 0
    w.s.lan_allow_public = True
    w.apply_remote()
    assert wait(app, lambda: w.remote is not None, 10)
    ok, r = w.remote.request_pair("127.0.0.1", "iPhone")
    assert wait(app, lambda: getattr(w, "pair_box", None) is not None and w.pair_box.isVisible(), 5)
    box = w.pair_box
    code = f"{r['code'][:3]} {r['code'][3:]}"
    assert "iPhone" in box.text() and code in box.informativeText()
    allow = next(b for b in box.buttons() if b.text() == "Allow")
    assert box.defaultButton() is not allow and box.escapeButton() is not allow     # (Enter / Esc: no)
    allow.click()
    app.processEvents()
    state, tok = w.remote.pair_status(r["id"], "127.0.0.1")
    assert state == "approved" and tok
    w.remote.stop()
    w.remote = None
