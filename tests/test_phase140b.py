"""Phase 140b – big pictures without a pause: a photo lies unpacked in the open PDF, a thing's move out of a scan is worked out
while it is selected. The pages must look exactly as before – each quick way is compared with the slow one."""
from __future__ import annotations

import io
import threading
import time

import numpy as np
import pymupdf as fitz
import pytest

from udp import page_objects as po
from udp import pdf_edit as pe
from udp import pdf_tools as pt
from udp import scan_edit as se

from .test_phase85 import qapp_85  # noqa: F401
from .test_phase99 import win as plain_win  # noqa: F401
from .test_phase140 import _wait, aside, scan, skin, win  # noqa: F401

pytestmark = pytest.mark.skipif(po._cv2() is None, reason="needs OpenCV")


def _open(path):
    pt.prepare(path)                                                   # (as the editor does, in a thread)
    return pe.EditSession(path)


def _look(doc, pno=0, dpi=110):
    p = doc[pno].get_pixmap(dpi=dpi)
    return np.frombuffer(p.samples, np.uint8).reshape(p.height, p.width, 3).astype(int)


@pytest.fixture(scope="module")
def files(scan, tmp_path_factory):  # noqa: F811
    d = tmp_path_factory.mktemp("b")
    one = fitz.open(scan / "scan.pdf")
    one.delete_page(1)
    one.save(d / "jpeg.pdf", garbage=3)                               # (its picture is used once: changed in place)
    one[0].set_rotation(90)
    one.save(d / "turned.pdf")
    one.close()
    from PIL import Image
    with Image.open(scan / "photo.png") as im:
        im.convert("L").save(d / "grey.png", dpi=(300, 300))
    return {"in place": str(d / "jpeg.pdf"), "patch": str(scan / "scan.pdf"), "photo": str(scan / "photo.png"),
            "turned": str(d / "turned.pdf"), "grey": str(d / "grey.png")}


# ================================================================== a photo lies unpacked
def test_an_open_photo_is_unpacked_and_the_saved_file_is_not(files, tmp_path):
    s = _open(files["photo"])
    x = s.doc.get_page_images(0)[0][0]
    assert s.doc.xref_get_key(x, "Filter")[0] == "null"
    before = _look(s.doc)
    out = str(tmp_path / "out.pdf")
    s.save_as(out)
    with fitz.open(out) as d:
        y = d.get_page_images(0)[0][0]
        assert d.xref_get_key(y, "Filter")[1] == "/FlateDecode"
        assert len(d.xref_stream(y)) == 2480 * 3513 * 3                # (exactly the pixels: the bytes behind them are gone)
        assert (_look(d) == before).all()
    assert s.doc.xref_get_key(x, "Filter")[0] == "null"                # the open one stays quick


def test_every_tool_that_saves_packs_it(files, tmp_path):
    out = str(tmp_path / "m.pdf")
    pt.prepare(files["photo"])
    pt.merge([files["photo"], files["grey"]], out)
    with fitz.open(out) as d:
        assert d.page_count == 2
        assert all(d.xref_get_key(i[0], "Filter")[1] == "/FlateDecode" for p in range(2) for i in d.get_page_images(p))


def test_only_plain_pictures_are_packed(tmp_path):
    from PIL import Image
    b = io.BytesIO()
    Image.effect_noise((900, 900), 60).convert("RGB").save(b, "JPEG")
    d = fitz.open()
    p = d.new_page()
    p.insert_image(fitz.Rect(0, 0, 200, 200), stream=b.getvalue())
    was = _look(d)
    assert se.pack_plain(d) == 0 and (_look(d) == was).all()


def test_a_changed_photo_goes_back_with_undo(files):
    s = _open(files["photo"])
    first = _look(s.doc)
    states = [first]
    for k in range(3):
        s.checkpoint()
        x = s.doc.get_page_images(0)[0][0]
        img = np.frombuffer(fitz.Pixmap(s.doc, x).samples, np.uint8).reshape(3513, 2480, 3).copy()
        img[200 + k * 300:400 + k * 300, 300:900] = (200, 30 * k, 40)
        key = pe.page_key(s.doc[0])
        se._store_picture(s.doc, x, img)
        assert s.doc.xref_get_key(x, "Filter")[0] == "null" and pe.page_key(s.doc[0]) != key
        assert (np.frombuffer(fitz.Pixmap(s.doc, x).samples, np.uint8).reshape(img.shape) == img).all()
        states.append(_look(s.doc))
    s.checkpoint()                                                     # (the oldest steps are packed meanwhile)
    end = time.monotonic() + 20
    while sum(isinstance(x, pe._Small) for x in s._undo) < 2 and time.monotonic() < end:
        s._tidy()
        time.sleep(0.02)
    assert [isinstance(x, pe._Small) for x in s._undo] == [True, True, False, False], [len(x) for x in s._undo]
    assert s.undo()
    for want in reversed(states[:-1]):
        assert s.undo() and (_look(s.doc) == want).all()
    assert s.redo() and (_look(s.doc) == states[1]).all()


def test_a_giant_scan_is_still_packed(monkeypatch, files):
    monkeypatch.setattr(se, "PLAIN_MAX", 1_000_000)
    monkeypatch.setattr(pt, "_kept", None)
    s = _open(files["photo"])
    x = s.doc.get_page_images(0)[0][0]
    assert s.doc.xref_get_key(x, "Filter")[1] == "/FlateDecode"
    se._store_picture(s.doc, x, np.full((3513, 2480, 3), 200, np.uint8))
    assert s.doc.xref_get_key(x, "Filter")[1] == "/FlateDecode" and abs(_look(s.doc) - 200).max() <= 1


# ================================================================== a thing moved out of a scan
def _things(doc):
    return [o for o in po.objects(doc, 0) if isinstance(o, po.ScanPicture) and o.thing is not None]


@pytest.mark.parametrize("kind", ["in place", "patch", "photo", "grey"])
def test_the_quick_move_is_the_slow_move(files, kind):
    looks, routes, stored = [], [], []
    for quick in (True, False):
        s = (_open if kind in ("photo", "grey") else pe.EditSession)(files[kind])
        for it in _things(s.doc)[:2]:
            work, _px = po.lift_job(s.doc, it)
            ready = work()
            assert ready.plan
            if not quick:
                ready = po.Lifted(ready)                               # (without what was worked out ahead)
            r = fitz.Rect(it.rect) + (15, 25, 15, 25)
            s.checkpoint()
            po.last_route = ""
            po.move_scan_picture(s.doc, it, tuple(r), ready=ready)
            routes.append(po.last_route)
        looks.append(_look(s.doc))
        stored.append([len(s.doc.xref_stream_raw(i[0])) for i in s.doc.get_page_images(0)][1:])
    assert (looks[0] == looks[1]).all()
    assert routes[:2] == routes[2:] and routes[0] == ("covered" if kind == "patch" else "changed")
    assert stored[0] == stored[1]


def test_a_plan_for_another_state_of_the_page_is_not_used(files):
    s = pe.EditSession(files["in place"])
    it = _things(s.doc)[-1]
    ready = po.lift_job(s.doc, it)[0]()
    s.doc[0].draw_rect(fitz.Rect(400, 700, 500, 760), color=(1, 0, 0), fill=(1, 0, 0))     # (the page changed meanwhile)
    x = s.doc.get_page_images(0)[0][0]
    img = np.frombuffer(fitz.Pixmap(s.doc, x).samples, np.uint8).reshape(3513, 2480, 3).copy()
    img[3300:3400, 300:900] = (0, 160, 0)
    se._store_picture(s.doc, x, img)
    assert not po._follow(s.doc, it, ready)
    po.move_scan_picture(s.doc, it, tuple(fitz.Rect(it.rect) + (15, 25, 15, 25)), ready=ready)
    a = _look(s.doc)
    k = 110 / 72
    red = a[int(730 * k), int(450 * k)]
    assert red[0] > 240 and red[1] < 60                                                             # both changes are still there
    assert a[int(3350 / 3513 * 842 * k), int(600 / 2480 * 595 * k), 1] > 130


def test_a_turned_page_still_moves(files):
    s = pe.EditSession(files["turned"])
    for it in [o for o in po.objects(s.doc, 0) if isinstance(o, po.ScanPicture)][:1]:
        job = po.lift_job(s.doc, it)
        po.move_scan_picture(s.doc, it, tuple(fitz.Rect(it.rect) + (5, 5, 5, 5)), ready=job[0]() if job else None)
    assert _look(s.doc).shape[1] > _look(s.doc).shape[0]


def _open_and_pick(app, win, path):  # noqa: F811
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    ed.obj_toggle.setChecked(True)
    ed.open_path(path)
    assert _wait(app, lambda: ed.session is not None and ed.session.path == path and not po.searching(ed.session.doc, 0) and
                 bool(_things(ed.session.doc)), 40)
    return ed, _things(ed.session.doc)[-1]


def test_dropped_before_it_was_cut_out_it_follows(qapp_85, win, files, aside):  # noqa: F811
    ed, it = _open_and_pick(qapp_85, win, files["in place"])
    ed._select(it, apply=False)
    assert ed._look_ready(ed.sel) is None                                      # (still being cut out)
    r = fitz.Rect(it.rect) + (20, 30, 20, 30)
    ed._moved(r)
    assert ed.sel is it and not ed.session._undo                              # nothing was waited for …
    assert _wait(qapp_85, lambda: isinstance(ed.sel, pe.ImageItem), 20)       # … and it moved
    assert abs(ed.sel.rect[0] - r.x0) < 8 and len(ed.session._undo) == 1
    ed.session.dirty = False


def test_another_pick_keeps_the_waiting_move(qapp_85, win, files, aside):  # noqa: F811
    """(30 Dec 2026, corrected: before, a click elsewhere right after the drop threw the move away without a word. The
    user moved it, so it is moved; the new pick stays picked.)"""
    ed, it = _open_and_pick(qapp_85, win, files["photo"])
    ed._select(it, apply=False)
    r = fitz.Rect(it.rect) + (20, 30, 20, 30)
    ed._moved(r)
    ed._select(None, apply=False)
    _wait(qapp_85, lambda: False, 2.5)
    assert len(ed.session._undo) == 1 and ed.sel is None
    assert any(isinstance(o, pe.ImageItem) and abs(o.rect[0] - r.x0) < 8 and abs(o.rect[1] - r.y0) < 8
               for o in ed._page_objects())
    ed.session.dirty = False


def test_the_scan_is_read_before_the_click(qapp_85, win, files, aside):  # noqa: F811
    ed, _it = _open_and_pick(qapp_85, win, files["in place"])
    assert _wait(qapp_85, lambda: bool(se._pix_cache(ed.session.doc)), 5)
    ed.session.dirty = False


# ================================================================== Settings, the two locks
def test_settings_say_what_they_looked_up_a_moment_later(qapp_85, win):  # noqa: F811
    from PySide6.QtWidgets import QLabel

    from udp.gui.settings_dialog import SettingsDialog
    d = SettingsDialog(win.s, win)
    d.show()
    names = [d.sections.tabText(i) for i in range(d.sections.count())]
    d.sections.setCurrentIndex(names.index("Torrents"))
    assert _wait(qapp_85, lambda: any("ready ✔" in x.text() or "missing – run setup.bat" in x.text() for x in d.findChildren(QLabel)), 20)
    d.sections.setCurrentIndex(names.index("Remote"))
    assert _wait(qapp_85, lambda: "http://" in d.r_addr.text() and not d.r_qr.pixmap().isNull(), 20)
    d.r_port.setValue(23456)
    assert _wait(qapp_85, lambda: ":23456/" in d.r_addr.text(), 10)
    d.close()


def test_adding_many_links_while_a_download_moves_cannot_hang(settings, tmp_path):
    from udp.db import Database
    from udp.manager import DownloadManager
    m = DownloadManager(settings, Database(tmp_path / "l.db"), autostart_loop=False)
    first = [m.add(f"https://a.example/{i}.zip", kind="http", start_now=False) for i in range(3)]
    end = time.monotonic() + 1.5
    done = []

    def add():
        while time.monotonic() < end:
            with m.together():
                time.sleep(0.001)
                m.add("https://a.example/x.zip", kind="http", start_now=False)
        done.append("add")

    def move():
        while time.monotonic() < end:
            m.move(first[0].id, 1)
        done.append("move")
    ts = [threading.Thread(target=f, daemon=True) for f in (add, move)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(12)
    assert sorted(done) == ["add", "move"]


# ================================================================== looking at the window's thread keeps nothing of it
def test_the_freeze_watcher_keeps_no_object_of_the_window(qapp_85, tmp_path):  # noqa: F811
    """A held frame kept a paint's objects alive and freed them in the watcher's thread, much later: a crash at a random place."""
    from udp.gui.idle_work import FreezeWatch
    freed = []

    class Painter:
        def __del__(self):
            freed.append(threading.current_thread().name)
    log = tmp_path / "freezes.log"
    fw = FreezeWatch(limit_s=0.5, log_path=log)

    def a_long_paint():
        p = Painter()
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            sum(range(2000))
        return p is None
    a_long_paint()
    assert freed == ["MainThread"]
    fw.stop()
    fw.thread.join(5)
    assert fw.reported == 1 and "a_long_paint" in log.read_text(encoding="utf-8")
