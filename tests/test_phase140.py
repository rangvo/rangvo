"""Phase 140 – no more freezes, and the four small faults of 27 Dec 2026.

A clock ticks in the window's own event loop while the real pages are made, opened and used. Every gap between two ticks is a
moment in which the window didn't answer. The longest gap of each action is checked against LIMIT_MS and written to
`smooth_report.txt` beside HANDOFF.md, so the numbers of the owner's PC can be read afterwards."""
from __future__ import annotations

import os
import threading
import time
import zlib

import pymupdf as fitz
import pytest

from udp.gui.idle_work import stack_of

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)
from .test_phase99 import win as plain_win  # noqa: F401  (the main window, 1366 × 768)

LIMIT_MS = 150                 # AGENTS.md: slower than this belongs off the window's thread
BIG_MS = 450                   # drawing a whole 8-megapixel picture, or changing its pixels (MuPDF, one thread): still open
REPORT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "smooth_report.txt")
_numbers: list[str] = []


class Clock:
    """The longest time the window didn't answer while something was done, and where the code was then."""

    def __init__(self, app):
        from PySide6.QtCore import QTimer
        self.app, self.last, self.worst, self.where, self.on = app, time.perf_counter(), 0.0, "", True
        self.timer = QTimer(interval=4)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.main = threading.main_thread().ident
        self._seen: list[tuple[float, str]] = []
        threading.Thread(target=self._look, daemon=True).start()

    def _tick(self):
        now = time.perf_counter()
        if now - self.last > self.worst:
            self.worst = now - self.last
            places = [w for t, w in self._seen if t == self.last]
            self.where = max(set(places), key=places.count) if places else ""
        self.last = now

    def _look(self):
        while self.on:
            time.sleep(0.02)
            since = self.last
            if time.perf_counter() - since > 0.09:
                stack = stack_of(self.main, 200)                          # (keeps no frame: Phase 140b)
                st = [f for f in stack if "udp" in f.filename and "test_" not in f.filename]
                deep = stack[-1:]                                         # (the very line, also outside the app's code)
                st = st[-3:] + [f for f in deep if st and f.filename != st[-1].filename]
                self._seen = self._seen[-400:] + [(since, " > ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
                                                                     for f in st))]

    def during(self, name: str, fn, until=None, s: float = 0.7, limit: float = LIMIT_MS) -> float:
        self.app.processEvents()
        self.worst, self.where, self.last = 0.0, "", time.perf_counter()
        fn()
        end = time.perf_counter() + (30 if until else s)
        while time.perf_counter() < end and not (until and until()):
            self.app.processEvents()
            time.sleep(0.001)
        self.app.processEvents()
        ms = self.worst * 1000
        _numbers.append(f"{ms:6.0f} ms  {'ok  ' if ms <= limit else 'SLOW'}  {name}" + (f"   ({self.where})" if ms > limit else ""))
        return ms


@pytest.fixture(scope="module", autouse=True)
def report():
    _numbers.clear()
    yield
    try:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(f"Rangvo Phase 140 – the longest time the window didn't answer, {time.strftime('%d-%m-%Y %H:%M')}\n"
                    f"Limit {LIMIT_MS} ms; a whole big scan or photo drawn or changed: {BIG_MS} ms (still open).\n\n"
                    + "\n".join(_numbers) + "\n")
    except OSError:
        pass


@pytest.fixture()
def skin(qapp_85):  # noqa: F811
    from udp.gui import theme
    if theme.SKIN != "Dark" or not qapp_85.styleSheet():
        theme.set_skin("Dark")
        theme.apply(qapp_85)


@pytest.fixture()
def win(skin, plain_win):  # noqa: F811
    return plain_win


@pytest.fixture()
def clock(qapp_85):  # noqa: F811
    c = Clock(qapp_85)
    yield c
    c.on = False
    c.timer.stop()


@pytest.fixture()
def aside(monkeypatch):
    """As in the app: scans are looked through, pictures opened in the background (other tests wait for them)."""
    from udp.gui import pdf_page
    monkeypatch.setattr(pdf_page, "SEARCH_ASIDE", True)


def _wait(app, ok, s=20.0):
    end = time.time() + s
    while time.time() < end and not ok():
        app.processEvents()
        time.sleep(0.004)
    return ok()


@pytest.fixture(scope="module")
def scan(tmp_path_factory):
    """A 300-dpi A4 scan with text, a stamp, a seal and a frame: as a PDF of two pages and as a PNG."""
    import io

    import numpy as np
    from PIL import Image, ImageDraw

    from .test_phase133a import BODY, NAVY, PAPER, _font, _seal, _stamp
    img = Image.new("RGB", (1200, 1700), PAPER)
    d = ImageDraw.Draw(img)
    for i in range(24):
        d.text((120, 420 + i * 42), BODY[i % 4], font=_font(30), fill=(40, 40, 44))
    _stamp(img, (640, 60), "RECEIVED", 12)
    _seal(img, 300, 240, 150, "RANGVO SOCIETY")
    d.rectangle((60, 30, 1140, 1660), outline=NAVY, width=4)
    a = np.asarray(img.resize((2480, 3513), Image.LANCZOS)).astype(np.int16)
    a = np.clip(a + np.random.default_rng(1).normal(0, 3, a.shape), 0, 255).astype(np.uint8)
    folder = tmp_path_factory.mktemp("scan")
    Image.fromarray(a).save(folder / "photo.png")
    b = io.BytesIO()
    Image.fromarray(a).save(b, "JPEG", quality=88)
    doc = fitz.open()
    for _ in range(2):
        p = doc.new_page(width=595, height=842)
        p.insert_image(p.rect, stream=b.getvalue())
    doc.save(folder / "scan.pdf")
    doc.close()
    return folder


# ------------------------------------------------------------------ A. the clock
def test_pages_are_made_and_opened_without_a_pause(qapp_85, win, clock):  # noqa: F811
    """What idle time does after each start (the Editor alone held the window 1.0–1.4 s), then every page opened."""
    from udp.gui import idle_work
    for page in idle_work.PAGE_PARTS:                           # (in the app: called by WarmFiles' thread)
        assert idle_work.load_parts(page)
    from udp.engine import media_engine
    from udp.gui import gc_guard
    media_engine._extractors()
    gc_guard.settle()                                           # (as idle_work does once everything is loaded)
    bad = []
    for key in win.IDLE_ORDER:
        steps = 0
        worst = 0.0
        while True:
            more = []
            ms = clock.during(f"making {key}, step {steps + 1}", lambda k=key, m=more: m.append(win._prebuild(k)), s=0.03)
            worst = max(worst, ms)
            line = _numbers.pop()
            if ms > LIMIT_MS:
                bad.append(line)
            if not more[0]:
                break
            steps += 1
            assert steps < 80, key
        _numbers.append(f"{worst:6.0f} ms  {'ok  ' if worst <= LIMIT_MS else 'SLOW'}  making {key} in {steps} steps (the longest)")
    assert win.page("video").editor_made and not win._half_pages
    for key in win.IDLE_ORDER:
        if key in win.pages:
            if clock.during(f"opening the page {key}", lambda k=key: win.show_page(k)) > LIMIT_MS:
                bad.append(_numbers[-1])
    win.show_page("video")
    if clock.during("opening the Editor", win.page("video").show_editor) > LIMIT_MS:
        bad.append(_numbers[-1])
    assert not bad, "\n".join(bad)


def test_settings_open_without_a_pause(qapp_85, win, clock):  # noqa: F811
    from udp.engine import media_engine
    from udp.gui import idle_work
    assert idle_work.load_parts("sites")                                      # (in the app: WarmFiles' thread)
    from udp.gui.settings_dialog import SettingsDialog
    media_engine._extractors()
    got = []
    bad = []
    if clock.during("opening Settings", lambda: (got.append(SettingsDialog(win.s, win)), got[0].show())) > LIMIT_MS:
        bad.append(_numbers[-1])
    d = got[0]
    assert [n for n, _h in d.SECTIONS if d.made(n)] == ["General"]            # (only what shows is made)
    for i in range(d.sections.count()):
        if clock.during(f"Settings → {d.sections.tabText(i)}", lambda i=i: d.sections.setCurrentIndex(i), s=0.4) > LIMIT_MS:
            bad.append(_numbers[-1])
    d.close()
    assert not bad, "\n".join(bad)


def test_a_scan_opens_and_can_be_used_while_it_is_searched(qapp_85, win, clock, scan, aside):  # noqa: F811
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from udp import page_objects as po
    from udp import pdf_edit as pe
    pe.installed_families()                                                   # (read ahead by WarmFiles)
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    ed.obj_toggle.setChecked(True)
    qapp_85.processEvents()
    bad = []

    def click(x, y):
        c = ed.view.canvas
        q = fitz.Point(x, y) * c.to_disp
        QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, QPoint(round(q.x), round(q.y)))
    looking = []

    def open_and_click():
        ed.open_path(str(scan / "scan.pdf"))
        looking.append((po.searching(ed.session.doc, 0), ed.look_l.isVisible()))
        click(150, 115)                                                       # (the seal – it isn't found yet)
        looking.append(ed.sel)
    ms = clock.during("a 300-dpi scan: open it, click its seal at once", open_and_click, until=lambda: ed.sel is not None,
                      limit=BIG_MS)
    assert looking == [(True, True), None]                                    # it says so, and nothing was waited for …
    assert isinstance(ed.sel, po.ScanPicture) and not ed.look_l.isVisible()   # … and the click counted all the same
    if ms > BIG_MS:
        bad.append(_numbers[-1])
    if clock.during("the scan's next page", lambda: ed.view.go(1),
                    until=lambda: not po.searching(ed.session.doc, 1)) > LIMIT_MS:
        bad.append(_numbers[-1])
    n = [type(o).__name__ for o in po.objects(ed.session.doc, 1)]
    assert n.count("ScanPicture") == 3                                        # stamp, seal and frame, as before
    ed.view.go(0)
    _wait(qapp_85, lambda: not po.searching(ed.session.doc, 0))
    click(150, 115)
    r = fitz.Rect(ed.sel.rect)
    _wait(qapp_85, lambda: ed._look_ready(ed.sel) is not None, 3)             # (cut out ahead while you press and drag)
    if clock.during("the seal moved to another place", lambda: ed._moved(r + (20, 30, 20, 30)), s=1.5, limit=BIG_MS) > BIG_MS:
        bad.append(_numbers[-1])
    assert isinstance(ed.sel, pe.ImageItem)                                   # it is selected at its new place
    ed.session.dirty = False
    assert not bad, "\n".join(bad)


def test_a_photo_opens_in_the_background(qapp_85, win, clock, scan, aside):  # noqa: F811
    """A 300-dpi PNG held the window about 4 s: made a PDF twice, on the window's thread."""
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    qapp_85.processEvents()
    path = str(scan / "photo.png")
    said = []

    def go():
        ed.open_path(path)
        said.append(ed.result.msg.text())
    ms = clock.during("a 300-dpi PNG opened in PDF Tools", go, until=lambda: ed.session is not None and
                      ed.session.path == path, limit=BIG_MS)
    assert said == ["Opening photo.png…"] and ed.session.doc.page_count == 1
    assert ms <= BIG_MS, _numbers[-1]


def test_a_click_elsewhere_drops_the_late_one(qapp_85, win, scan, aside):  # noqa: F811
    from udp import page_objects as po
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    ed.obj_toggle.setChecked(True)
    ed.open_path(str(scan / "scan.pdf"))
    ed._clicked(150, 115)
    assert ed._late_click == (150, 115)
    ed.view.go(1)                                                             # (on to the next page before it was found)
    assert _wait(qapp_85, lambda: not po.searching(ed.session.doc, 1))
    _wait(qapp_85, lambda: False, 0.3)
    assert ed.sel is None


def test_many_links_are_added_at_once(qapp_85, win, clock):  # noqa: F811
    """500 links from the Link Grabber held the window for over 20 seconds: the Downloads list was made again for each."""
    from PySide6.QtCore import Qt

    from udp.grabber import GrabbedLink
    win.show_page("grabber")
    g = win.page("grabber")
    g.add_links([GrabbedLink(url=f"https://example.com/f{i}.zip", name=f"f{i}.zip", category="Archives", kind="http", source="a")
                 for i in range(500)])
    for r in range(g.table.rowCount()):
        g.table.item(r, 0).setCheckState(Qt.Checked)
    made = []
    real = win.downloads.rebuild
    win.downloads.rebuild = lambda: (made.append(1), real())
    ms = clock.during("500 links added to Downloads", lambda: g.download(False))
    assert len(win.m.items) == len(win.m.db.load_all()) == 500 and win.downloads.model.rowCount() == 500
    assert len(made) <= 4 and ms <= BIG_MS, _numbers[-1]


# ------------------------------------------------------------------ the search and the PDF of a picture: the same results
def test_the_search_finds_the_same_in_the_background(scan):
    from udp import page_objects as po
    a, b = fitz.open(scan / "scan.pdf"), fitz.open(scan / "scan.pdf")
    now = po.objects(a, 0)
    jobs, got = [], []
    soon = []
    assert po.search_scan(b, 0, lambda fn, done: jobs.append((fn, done)), got.append, soon.append)
    assert not jobs and po.search_scan(b, 0, None, None)                      # (it waits for a free moment; asked once)
    soon[0]()                                                                 # the page drawn small …
    assert not jobs and len(soon) == 2                                        # (31 Dec 2026: two short steps, not one long one)
    soon[1]()                                                                 # … the scan's own pixels
    assert po.searching(b, 0)
    with po.softly():
        soft = po.objects(b, 0)
    assert soft and not [o for o in soft if isinstance(o, po.ScanPicture)]
    fn, done = jobs[0]
    t = threading.Thread(target=fn)
    t.start()
    later = po.objects(b, 0)                                                  # (asked for in earnest: it waits)
    t.join()
    done()
    assert got == [0] and not po.searching(b, 0)
    assert [(type(o).__name__, o.rect) for o in later] == [(type(o).__name__, o.rect) for o in now]
    assert not po.search_scan(b, 0, None, None)                               # (known now)


def test_deflate_is_an_ordinary_zlib_stream():
    from udp.scan_edit import deflate
    for n in (0, 10, (1 << 20) + 7, 5_000_003):
        raw = os.urandom(n // 2) + bytes(n - n // 2)
        assert zlib.decompress(deflate(raw)) == raw


@pytest.mark.parametrize("mode,ext", [("RGB", "png"), ("L", "png"), ("P", "png"), ("1", "png"), ("RGB", "tif"), ("RGB", "bmp")])
def test_a_picture_becomes_the_same_page(tmp_path, scan, mode, ext):
    from PIL import Image

    from udp import pdf_tools as pt
    p = tmp_path / f"a.{ext}"
    with Image.open(scan / "photo.png") as im:
        im.resize((620, 878)).convert(mode).save(p, dpi=(150, 150))
    with fitz.open(p) as pic:
        want = fitz.open("pdf", pic.convert_to_pdf())
    got = fitz.open("pdf", pt.picture_pdf(str(p)))
    assert abs(got[0].rect.width - want[0].rect.width) < 0.01 and abs(got[0].rect.height - want[0].rect.height) < 0.01
    import numpy as np
    a, b = (np.frombuffer(d[0].get_pixmap(dpi=96).samples, np.uint8).astype(int) for d in (got, want))
    assert abs(a - b).max() <= 2


def test_odd_pictures_go_the_ordinary_way(tmp_path):
    from PIL import Image

    from udp import pdf_tools as pt
    Image.new("RGBA", (40, 40), (255, 0, 0, 90)).save(tmp_path / "clear.png")
    im = Image.new("RGB", (40, 40), "red")
    im.save(tmp_path / "two.tif", save_all=True, append_images=[im])
    (tmp_path / "bad.png").write_bytes(b"no picture")
    for n in ("clear.png", "two.tif", "bad.png"):
        assert pt.picture_pdf(str(tmp_path / n)) is None, n
    pt.prepare(str(tmp_path / "two.tif"))                                     # (the helper process)
    assert not pt.needs_preparing(str(tmp_path / "two.tif"))
    assert pt.open_pdf(str(tmp_path / "two.tif")).page_count == 2
    im.save(tmp_path / "two.tif")                                             # (changed since: read again)
    assert pt.needs_preparing(str(tmp_path / "two.tif")) and pt.open_pdf(str(tmp_path / "two.tif")).page_count == 1


# ------------------------------------------------------------------ Settings: nothing is lost
def test_save_keeps_every_field_of_sections_never_opened(qapp_85, settings):  # noqa: F811
    import copy
    import dataclasses

    from udp.gui.settings_dialog import SettingsDialog
    settings.proxy = "http://127.0.0.1:9"
    settings.archive_passwords = ["one", "two"]
    settings.speed_rules = [{"start": "09:00", "end": "18:00", "kbps": 512, "days": [0, 1, 2, 3, 4]}]
    settings.webdav_url = "https://example.com/dav"
    settings.max_retries = 7
    was = copy.deepcopy(settings)
    d = SettingsDialog(settings)
    d.parallel.setValue(settings.max_parallel + 1)
    d._save()
    new = d.result_settings()
    changed = [f.name for f in dataclasses.fields(new) if getattr(new, f.name) != getattr(was, f.name)]
    assert changed == ["max_parallel"]


def test_save_reads_every_section_that_was_opened(qapp_85, settings):  # noqa: F811
    from udp.gui.settings_dialog import SettingsDialog
    d = SettingsDialog(settings)
    d.sections.setCurrentIndex([n for n, _h in d.SECTIONS].index("Connection"))
    assert d.made("Connection") and not d.made("Library")
    d.retries.setValue(9)
    d.goal.setValue(25)                                                       # (a field asked for: its section is made)
    assert d.made("Library") and not d.made("Player")
    with pytest.raises(AttributeError):
        _ = d.there_is_no_such_field
    d._save()
    s = d.result_settings()
    assert s.max_retries == 9 and s.reading_goal_min == 25


def test_every_field_that_is_saved_belongs_to_the_section_that_makes_it():
    import dis

    from udp.gui import settings_dialog as sd
    how = dict(sd.SettingsDialog.SECTIONS)
    assert len(sd.SettingsDialog.SAVERS) == 12
    for name, saver in sd.SettingsDialog.SAVERS:
        code = getattr(sd.SettingsDialog, saver).__code__
        codes = [code, *(c for c in code.co_consts if hasattr(c, "co_code"))]
        read = {i.argval for c in codes for i in dis.get_instructions(c) if i.opname in ("LOAD_ATTR", "LOAD_METHOD")}
        every = {f for h in how.values() for f in sd._fields_of(h)}
        assert read & every and not (read & every) - sd._fields_of(how[name]), name


# ------------------------------------------------------------------ pages in steps
def test_a_page_begun_in_idle_time_is_finished_when_it_is_opened(qapp_85, win):  # noqa: F811
    assert win._prebuild("library") and "library" in win._half_pages and "library" not in win.page_widgets
    win.show_page("library")
    assert win.current_page() == "library" and "library" not in win._half_pages
    p = win.page_widgets["library"]
    assert p.made and p.isVisible() and win.headers["library"].isVisible()
    assert win._prebuild("video") and win._half_pages
    win.finish_half_pages()                                                   # (the app closes, or the skin changes)
    assert win.page_widgets["video"].made


def test_the_editor_half_made_is_finished_when_it_is_opened(qapp_85, win):  # noqa: F811
    from udp.gui.video_editor import EditorTab
    vp = win.page("video")
    assert vp.prebuild() and vp.prebuild() and not vp.editor_made and not vp._half.isVisible()
    win.show_page("video")
    vp.show_editor()
    assert vp.editor_made and vp.editor.isVisible() and vp._half is None
    whole = EditorTab(win.s)                                                  # (made at once: the same things in it)
    from PySide6.QtWidgets import QWidget
    assert len(whole.findChildren(QWidget)) == pytest.approx(len(vp.editor.findChildren(QWidget)), abs=12)
    whole.shutdown()
    whole.deleteLater()


def test_drop_down_lists_keep_their_look(qapp_85, win):  # noqa: F811
    """(The app-wide listener that gives it to them steps aside while pages are made.)"""
    from PySide6.QtWidgets import QComboBox

    from udp.gui import theme
    boxes = [b for k in ("video", "pdf", "images") for b in win.page(k).findChildren(QComboBox)] + \
        win.page("video").editor.findChildren(QComboBox)
    plain = [b for b in boxes if b.view().itemDelegate().metaObject().className() == "QComboBoxDelegate"]
    assert len(boxes) > 30 and not plain
    assert not theme._HUB.aside


def test_idle_work_sets_aside_what_stays(qapp_85, win, monkeypatch):  # noqa: F811
    from udp.gui import gc_guard, idle_work
    calls = []
    monkeypatch.setattr(gc_guard, "settle", lambda: calls.append(len(win.page_widgets)))
    monkeypatch.setattr(idle_work, "QUIET_S", 0.0)
    monkeypatch.setattr(idle_work, "FIRST_DELAY_MS", 0)
    monkeypatch.setattr(idle_work, "warm_parts", lambda: None)
    monkeypatch.setattr(type(win), "IDLE_ORDER", ("images", "search"))
    monkeypatch.delenv("UDP_NO_IDLE_BUILD")
    before = len(win.page_widgets)
    win.start_idle_work()
    assert _wait(qapp_85, lambda: len(calls) == 2, 15)
    assert calls == [before, before + 2] and not win.idle.steps              # (first what was loaded, last the pages)
    win.idle.stop()


# ------------------------------------------------------------------ B. the four small faults
def test_edit_video_opens_quick_edit(qapp_85, win, tmp_path):  # noqa: F811
    from PySide6.QtWidgets import QMenu

    from udp.gui.file_actions import add_file_actions
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"0")
    m = add_file_actions(QMenu(), win.open_file_in_app, str(f))
    acts = {a.text(): a for a in m.actions()}
    assert list(acts)[:3] == ["Play", "Edit video…", "Open in the Editor"]
    acts["Edit video…"].trigger()
    vp = win.page("video")
    assert win.current_page() == "video" and vp.tabs.currentWidget() is vp.quick and vp.quick.files == [str(f)]


def test_ctrl_o_works_right_after_ctrl_5(qapp_85, win, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    asked = []
    pdf = win.page("pdf")
    monkeypatch.setattr(pdf.tool("edit"), "_open_another", lambda: asked.append("edit"))
    win.activateWindow()
    win.nav.setFocus()                                                        # (the keyboard is on the menu)
    key = next(n for n, k in enumerate(win._numbered_pages(), 1) if k == "pdf")
    QTest.keyClick(win, getattr(Qt, f"Key_{key}"), Qt.ControlModifier)
    qapp_85.processEvents()
    assert win.current_page() == "pdf"
    QTest.keyClick(win.focusWidget() or win, Qt.Key_O, Qt.ControlModifier)
    qapp_85.processEvents()
    assert asked == ["edit"]
    win.show_page("downloads")
    QTest.keyClick(win, Qt.Key_O, Qt.ControlModifier)                         # (another page: not PDF Tools' business)
    assert asked == ["edit"]


@pytest.mark.parametrize("font,serif,mono,kind", [
    ("ABCDEF+NimbusSans-Regular", True, False, "sans"), ("NimbusSanL-Regu", True, False, "sans"),
    ("Helvetica-Bold", True, False, "sans"), ("TeXGyreHeros-Bold", False, False, "sans"), ("OpenSans", True, False, "sans"),
    ("NimbusRomNo9L-Regu", False, False, "serif"), ("LiberationSerif", False, False, "serif"),
    ("TimesNewRomanPSMT", False, False, "serif"), ("NimbusMonL-Regu", False, False, "mono"),
    ("MonotypeCorsiva", True, False, "serif"), ("Unknown-Font", True, False, "serif"), ("Unknown-Font", False, True, "mono"),
    ("Unknown-Font", False, False, "sans")])
def test_sans_stays_sans_and_serif_stays_serif(font, serif, mono, kind):
    from udp import pdf_edit as pe
    assert pe.font_kind(font, serif, mono) == kind


def test_nimbus_sans_is_edited_in_arial(monkeypatch):
    from udp import pdf_edit as pe
    pc = {n: {"name": f, "regular": f"C:/{n}.ttf", "bold": f"C:/{n}bd.ttf"} for n, f in (
        ("arial", "Arial"), ("timesnewroman", "Times New Roman"), ("couriernew", "Courier New"))}      # (a plain Windows PC)
    monkeypatch.setattr(pe, "font_index", lambda: pc)
    monkeypatch.setattr(pe, "_ps_index", {})
    assert pe.match_font("ABCDEF+NimbusSans-Bold", True, False, serif=True).name == "Arial"
    assert pe.match_font("NimbusRomNo9L-Regu", serif=False).name == "Times New Roman"


@pytest.mark.parametrize("size,purpose", [("360x640", "short"), ("480x480", "look"), ("640x360", "youtube")])
def test_quick_edit_starts_with_the_clips_own_shape(qapp_85, tmp_path, settings, size, purpose):  # noqa: F811
    import subprocess

    from udp.gui.quick_edit import QuickEditTab
    from udp.tools import ffmpeg_exe
    f = tmp_path / "c.mp4"
    subprocess.run([ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i", f"color=red:s={size}:d=1", str(f)], check=True)
    q = QuickEditTab(settings)
    q.add_files([str(f)])
    assert _wait(qapp_85, lambda: q.purposes[purpose].isChecked(), 15)
    _wait(qapp_85, lambda: False, 0.4)
    assert q.purposes[purpose].isChecked()
    assert ("tall" in q.steps()) == (purpose == "short")
    q.shutdown()


def test_what_you_picked_yourself_stays(qapp_85, tmp_path, settings, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from udp.gui import quick_edit
    monkeypatch.setattr(quick_edit.ve, "probe", lambda f: SimpleNamespace(width=1080, height=1920))
    f = tmp_path / "c.mp4"
    f.write_bytes(b"0")
    q = quick_edit.QuickEditTab(settings)
    q.purposes["talk"].click()
    q.add_files([str(f)])
    _wait(qapp_85, lambda: False, 0.4)
    assert q.purposes["talk"].isChecked()
    q.shutdown()
