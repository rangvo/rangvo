"""A list of every control the app shows, to prove a new version lost none (written after Phase 67).

    python scripts/feature_inventory.py <app folder> <out.json>       every button, tick box, field, list and slider
                                                                       of the 15 PDF tools and the main pages
    python scripts/feature_inventory.py --compare old.json new.json    what is missing (-) or new (+)

Run it on a copy of the previous version and on the new one before every release: a "-" line is a control that
has gone – it must be on purpose and written in PHASES.md ("Deleted, and why"). Runs without a screen
(QT_QPA_PLATFORM=offscreen) and with its own empty data folder, so your settings and library are not touched.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

PAGES = ("downloads", "grabber", "finder", "video", "images", "recorder", "player", "library")


def inventory(app_dir: str) -> dict[str, list[str]]:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["UDP_DATA_DIR"] = tempfile.mkdtemp(prefix="udp-inventory-")
    sys.path.insert(0, os.path.abspath(app_dir))
    from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QDoubleSpinBox, QLineEdit,
                                   QListWidget, QSlider, QSpinBox, QTableWidget, QTreeWidget)
    app = QApplication.instance() or QApplication([])
    from udp import config
    from udp.gui import theme
    s = config.load()
    s.use_gpu = False
    theme.apply(app, s.skin)

    def pump(t):
        end = time.time() + t
        while time.time() < end:
            app.processEvents()
            time.sleep(0.02)

    kinds = (QAbstractButton, QComboBox, QLineEdit, QSlider, QSpinBox, QDoubleSpinBox, QListWidget, QTreeWidget,
             QTableWidget)
    out: dict[str, list[str]] = {}

    def collect(root, tag):
        found = set()
        for cls in kinds:
            for w in root.findChildren(cls):
                if w.objectName().startswith("qt_"):
                    continue
                txt = w.text() if isinstance(w, (QAbstractButton, QLineEdit)) else ""
                if isinstance(w, QAbstractButton) and w.property("full"):
                    txt = str(w.property("full"))            # (Phase 68: a narrow bar shows a short name – the
                                                             # control is the same, so its full name is listed)
                ph = w.placeholderText() if isinstance(w, QLineEdit) else ""
                if isinstance(w, QLineEdit):
                    txt = ""                                 # (a field's content changes; its hint doesn't)
                txt = txt.replace("&", "")
                # a control is known by its words; by its tooltip only when it has none (an icon button) – so a
                # tooltip added later doesn't count as a lost control
                tip = getattr(w, "_ready_tip", "") if getattr(w, "_ready_off", False) else w.toolTip()
                # (Phase 88: a faded control shows what it needs instead of its tip – its own tip names it)
                found.add("|".join((cls.__name__, txt, "" if txt or ph else (tip or "")[:60], ph[:40])))
        out[tag] = sorted(found)

    from udp.gui.pdf_page import TOOLS, PdfToolsPage
    pg = PdfToolsPage(s)
    pg.resize(1600, 900)
    pg.show()
    pump(0.5)
    for key, *_ in TOOLS:
        collect(pg.show_tool(key), "pdf:" + key)
        pump(0.2)
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    db = Database(os.path.join(os.environ["UDP_DATA_DIR"], "inventory.db"))
    win = MainWindow(DownloadManager(s, db), ConverterQueue(s, db), Bridge())
    win.resize(1600, 940)
    win.show()
    pump(1)
    for key in PAGES:
        try:
            win.show_page(key)
            pg = win.page_widgets.get(key)
            if hasattr(pg, "prebuild"):                  # (Phase 92: parts made when first needed – made now)
                pg.prebuild()
            pump(0.8)
            collect(win.centralWidget(), "main:" + key)
        except Exception as e:  # noqa: BLE001
            out["main:" + key] = [f"ERROR {e}"]
    return out


def compare(old: dict, new: dict) -> int:
    gone = 0
    for tag in sorted(set(old) | set(new)):
        a, b = set(old.get(tag, [])), set(new.get(tag, []))
        if a == b:
            continue
        print("==", tag)
        for x in sorted(a - b):
            print("  -", x)
            gone += 1
        for x in sorted(b - a):
            print("  +", x)
    print(f"{gone} control(s) missing in the new version" if gone else "nothing missing")
    return 1 if gone else 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--compare":
        sys.exit(compare(json.load(open(sys.argv[2], encoding="utf-8")),
                         json.load(open(sys.argv[3], encoding="utf-8"))))
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    data = inventory(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(data, f, indent=0, ensure_ascii=False)
    print({k: len(v) for k, v in data.items()})
