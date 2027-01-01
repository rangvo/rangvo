"""TEMPORARY probe (12 Dec 2026) – not part of the suite: preview_probe.bat runs it alone.
Repeats test_gui's converter steps and writes what the edit preview label shows over time to preview_probe.txt
(Rangvo folder), so the reason the preview stays empty can be seen. Delete with preview_probe.bat's file when done."""
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from udp.converter import ConverterQueue  # noqa: E402
from udp.db import Database  # noqa: E402
from udp.gui import theme  # noqa: E402
from udp.gui.bridge import Bridge  # noqa: E402
from udp.gui.main_window import MainWindow  # noqa: E402
from udp.manager import DownloadManager  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "preview_probe.txt"


def test_probe_edit_preview(settings, tmp_path, sample_video):
    lines = []

    def log(*a):
        lines.append(f"{time.strftime('%H:%M:%S')} " + " ".join(str(x) for x in a))

    app = QApplication.instance() or QApplication([])
    theme.apply(app)

    def pump(secs=0.3):
        end = time.time() + secs
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)
    try:
        settings.use_gpu = False
        db = Database(tmp_path / "g.db")
        conv = ConverterQueue(settings, db)
        m = DownloadManager(settings, db)
        win = MainWindow(m, conv, Bridge())
        win.resize(1280, 720)
        win.show()
        ct = win.converter_tab
        win.open_converter_with([str(sample_video)])
        log("files after open:", ct.files.files())
        ct.op.setCurrentIndex(ct.op.findData("extract_audio"))
        ct.out.setText(str(tmp_path / "conv_out"))
        ct._start()
        log("extract_audio idle:", conv.wait_idle(60))
        pump(1.0)
        ct.tick()
        log("job row status:", ct.table.item(0, 2).text() if ct.table.item(0, 2) else None)
        log("files after the job:", ct.files.files())
        ct.files.add_files([str(sample_video)])
        log("files after add:", ct.files.files(), "current:",
            ct.files.currentItem().text() if ct.files.currentItem() else None)
        ct.op.setCurrentIndex(ct.op.findData("edit"))
        ct.e_text.setText("Tanmoy")
        ct.e_crop.setCurrentIndex(ct.e_crop.findData("1:1"))
        log("edit options:", ct.edit_options())
        t0 = time.time()
        ct._edit_preview()
        log("after _edit_preview: label text =", repr(ct.e_preview.text()), "token", getattr(ct, "_e_token", None))
        last = None
        while time.time() - t0 < 30:
            pump(0.25)
            state = (ct.e_preview.text(), ct.e_preview.pixmap().isNull(), getattr(ct, "_e_token", None),
                     getattr(ct, "_e_src", None), tuple(ct.files.files()))
            if state != last:
                log(f"+{time.time() - t0:.1f}s label={state[0]!r} pixmap_null={state[1]} token={state[2]} "
                    f"src={state[3]!r} files={list(state[4])}")
                last = state
            if not state[1]:
                break
        log("RESULT:", "preview shown" if not ct.e_preview.pixmap().isNull() else "preview EMPTY")
        win.close()
    except Exception as e:  # noqa: BLE001
        import traceback
        log("PROBE ERROR:", e, traceback.format_exc())
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
