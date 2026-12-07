"""Phase 84 – click every button and every menu item of Video & Audio like a user, with a video clip, a title and
nothing selected, and record what really happens (a window opened, the project changed, a message, the playhead
moved – or nothing at all, or an error). A developer tool: run it after changing the editor and read the table.

Usage:  python scripts/click_through_video.py <app folder> <folder with raw_talk.mp4 and shaky.mp4> <out.tsv>
(any two short videos with those names will do). Runs offscreen; nothing is saved outside a temporary folder."""
import json, os, sys, time, tempfile, hashlib, logging
ROOT, MEDIA, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ["UDP_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, ROOT)
from PySide6.QtWidgets import (QApplication, QMessageBox, QDialog, QFileDialog, QInputDialog, QAbstractButton, QMenu,
                               QColorDialog, QToolButton, QPushButton, QCheckBox, QRadioButton)
app = QApplication([])
from udp.gui import theme; theme.apply(app)

events = []
def note(kind, text=""):
    events.append(f"{kind}:{str(text)[:120]}")

QMessageBox.question = staticmethod(lambda *a, **k: note("question", a[2] if len(a) > 2 else "") or QMessageBox.No)
QMessageBox.warning = staticmethod(lambda *a, **k: note("warning", a[2] if len(a) > 2 else "") or 0)
QMessageBox.information = staticmethod(lambda *a, **k: note("info", a[2] if len(a) > 2 else "") or 0)
QMessageBox.critical = staticmethod(lambda *a, **k: note("critical", a[2] if len(a) > 2 else "") or 0)
QMessageBox.exec = lambda self: note("msgbox", self.text()) or 0
QFileDialog.getOpenFileName = staticmethod(lambda *a, **k: (note("open-file") or "", ""))
QFileDialog.getOpenFileNames = staticmethod(lambda *a, **k: (note("open-files") or [], ""))
QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (note("save-file") or "", ""))
QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: note("folder") or "")
QInputDialog.getText = staticmethod(lambda *a, **k: (note("ask-text", a[2] if len(a) > 2 else "") or "", False))
QInputDialog.getItem = staticmethod(lambda *a, **k: (note("ask-item") or "", False))
QInputDialog.getDouble = staticmethod(lambda *a, **k: (note("ask-number") or 0.0, False))
QInputDialog.getInt = staticmethod(lambda *a, **k: (note("ask-number") or 0, False))
QColorDialog.getColor = staticmethod(lambda *a, **k: note("colour-window") or __import__("PySide6.QtGui", fromlist=["QColor"]).QColor())
QDialog.exec = lambda self: note("dialog", self.windowTitle()) or 0
_open = QDialog.open
QDialog.open = lambda self: (note("dialog", self.windowTitle()), self.hide())
QMenu.popup = lambda self, *a: note("menu", ",".join(x.text() for x in self.actions() if x.text())[:100])

errors = []
class H(logging.Handler):
    def emit(self, r):
        if r.levelno >= logging.ERROR:
            errors.append(r.getMessage()[:200] + (" " + str(r.exc_info[1])[:150] if r.exc_info else ""))
logging.getLogger().addHandler(H())
def hook(t, v, tb):
    import traceback
    errors.append("EXC " + "".join(traceback.format_exception(t, v, tb))[-600:])
    print("UNCAUGHT", "".join(traceback.format_exception(t, v, tb))[-800:], flush=True)
sys.excepthook = hook

from udp import config
from udp.db import Database
from udp.manager import DownloadManager
from udp.converter import ConverterQueue
from udp.gui.bridge import Bridge
from udp.gui.main_window import MainWindow

def pump(t):
    e = time.time() + t
    while time.time() < e:
        app.processEvents(); time.sleep(0.01)

def wait(cond, t=20):
    e = time.time() + t
    while time.time() < e:
        app.processEvents()
        if cond(): return True
        time.sleep(0.03)
    return False

d = tempfile.mkdtemp()
s = config.Settings(download_dir=os.path.join(d, "Downloads"))
db = Database(os.path.join(d, "x.db"))
m = DownloadManager(s, db)
w = MainWindow(m, ConverterQueue(s, db), Bridge())
w.resize(1600, 900); w.show(); pump(1.0)
w.show_page("video"); pump(0.5)
from udp.gui.video_editor import EditorTab, VideoPage
vp = w.page("video")
ed = vp.findChild(EditorTab)
vp.tabs.setCurrentWidget(ed)            # (Video & Audio opens on Quick edit since Phase 85 – the Editor is tried)
pump(0.3)
ed.import_files([f"{MEDIA}/raw_talk.mp4", f"{MEDIA}/shaky.mp4"])
wait(lambda: len([x for x in ed.project.media.values() if not x.generated]) == 2)
mids = [x.id for x in ed.project.media.values() if not x.generated]
ed.place_media(mids, None, 0.0)
wait(lambda: len(ed.project.clips) >= 3)
ed.set_playhead(2.0)
ed.add_generator("big", None, 2.0) if any(k == "big" for k, *_ in __import__("udp.vtitles", fromlist=["PRESETS"]).PRESETS) else None
pump(1.0)
BASE = ed.project.copy()
first_video = min((c for c in ed.project.clips if ed.project.track(c.track).kind == "video" and not ed.project.media_of(c).generated), key=lambda c: c.start)

def state():
    p = ed.project
    h = hashlib.md5(json.dumps(p.to_dict(), sort_keys=True, default=str).encode()).hexdigest()[:8]
    sb = w.statusBar().currentMessage()
    msg = getattr(ed, "status", None)
    say = msg.text() if msg is not None and hasattr(msg, "text") else ""
    tops = sorted(x.windowTitle() for x in app.topLevelWidgets() if x.isVisible() and x is not w)
    return h, say, sb, tuple(tops), round(ed.playhead, 2), ed.effect_tabs.currentIndex(), ed.props.currentIndex()

def name_of(b):
    t = b.text().replace("&", "").strip() if hasattr(b, "text") else ""
    tip = b.toolTip().split("\n")[0][:70] if b.toolTip() else ""
    return t or tip or b.objectName() or type(b).__name__

rows = []
TARGET = {"id": None}
BASE_H = None
def restore():
    global BASE_H
    h = hashlib.md5(json.dumps(ed.project.to_dict(), sort_keys=True, default=str).encode()).hexdigest()
    if BASE_H is None:
        BASE_H = hashlib.md5(json.dumps(BASE.to_dict(), sort_keys=True, default=str).encode()).hexdigest()
    if h != BASE_H:
        ed._set_project(BASE.copy())
        pump(0.3)
    ed.monitor.play(False)
    ed.set_playhead(2.5)
    ed.timeline.set_selection({TARGET["id"]} if TARGET["id"] else set())
    pump(0.15)

def try_click(label, fn, where):
    print("TRY", where, label, flush=True)
    events.clear(); errors.clear()
    restore()
    before = state()
    try:
        fn()
    except Exception as e:  # noqa
        errors.append(f"RAISE {type(e).__name__}: {e}")
    pump(0.6)
    after = state()
    changed = []
    if after[0] != before[0]: changed.append("project changed")
    if after[1] != before[1] and after[1]: changed.append(f"says: {after[1][:90]}")
    if after[2] != before[2] and after[2]: changed.append(f"status: {after[2][:80]}")
    if after[3] != before[3]: changed.append(f"windows: {after[3]}")
    if after[4] != before[4]: changed.append(f"playhead {before[4]}→{after[4]}")
    if after[5] != before[5] or after[6] != before[6]: changed.append("panel switched")
    print("   ->", "; ".join(events)[:80], "|", "; ".join(changed)[:80], "|", " | ".join(errors)[:200], flush=True)
    rows.append((where, label, "; ".join(events) or "-", "; ".join(changed) or "-", " | ".join(errors) or "-"))
    # tidy up: close new windows, undo project change
    for x in app.topLevelWidgets():
        if x.isVisible() and x is not w and isinstance(x, (QDialog,)):
            x.reject()
    pump(0.1)

# every visible, enabled button in the editor (toolbar, panels, monitor)
def buttons(root):
    out = []
    for b in root.findChildren(QAbstractButton):
        if b.isVisible() and b.isEnabled() and b.window() is w:
            out.append(b)
    return out

seen = set()
title_clip = next(c for c in ed.project.clips if ed.project.media_of(c).generated)
for sel_mode, tid in (("video clip", first_video.id), ("title", title_clip.id), ("nothing", None)):
    TARGET["id"] = tid
    restore()
    pump(0.4)
    for b in buttons(ed):
        try:
            key = (name_of(b), b.parentWidget().objectName() if b.parentWidget() else "")
            bm = b.menu() if hasattr(b, "menu") else None
        except RuntimeError:
            continue
        if key in seen: continue
        seen.add(key)
        if bm is not None:
            bm.aboutToShow.emit()
            acts = [(a, a.text(), a.menu()) for a in bm.actions() if not a.isSeparator() and a.isEnabled()]
            for a, atext, amenu in acts:
                try:
                    a.text()
                except RuntimeError:
                    continue
                if amenu is not None:
                    for a2 in [x for x in amenu.actions() if not x.isSeparator() and x.isEnabled()]:
                        try_click(f"{name_of(b)} ▸ {atext} ▸ {a2.text()}", a2.trigger, f"{sel_mode} / menu")
                    continue
                try_click(f"{name_of(b)} ▸ {atext}", a.trigger, f"{sel_mode} / menu")
            if b.popupMode() if isinstance(b, QToolButton) else False:
                continue
        if isinstance(b, (QCheckBox, QRadioButton)) or b.isCheckable():
            try_click(name_of(b) + " (toggle)", b.click, f"{sel_mode}")
            try_click(name_of(b) + " (toggle back)", b.click, f"{sel_mode}")
        else:
            try_click(name_of(b), b.click, f"{sel_mode}")
# the smart menu, with the video clip selected
TARGET["id"] = first_video.id
for a in ed._smart_menu().actions():
    if a.isSeparator(): continue
    if a.menu():
        for a2 in a.menu().actions():
            try_click(f"Smart ▸ {a.text()} ▸ {a2.text()}", a2.trigger, "smart")
        continue
    try_click(f"Smart ▸ {a.text()}", a.trigger, "smart")

with open(OUT, "w", encoding="utf-8") as f:
    f.write("where\tcontrol\tevents\twhat changed\terrors\n")
    for r in rows:
        f.write("\t".join(x.replace("\t", " ").replace("\n", " ") for x in r) + "\n")
print("controls tried:", len(rows))
print("with errors:", sum(1 for r in rows if r[4] != "-"))
print("no visible effect:", sum(1 for r in rows if r[2] == "-" and r[3] == "-"))
w.close(); pump(0.3); m.shutdown()
