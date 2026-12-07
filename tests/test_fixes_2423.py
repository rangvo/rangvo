"""2.42.3 – the owner chose the new logo ("A · Colour ribbon": a lowercase r drawn as one ribbon of colour) and it is
the app's icon everywhere: window, taskbar and tray (assets/icon.ico), the side bar, the installer and the browser
extensions – all made from assets/logo.svg by scripts/make_icons.py. (The phone link's one-time QR code is tested in
test_remote.py.)"""
import pathlib
import struct

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_the_icon_file_has_every_size_windows_uses():
    ico = (ROOT / "assets" / "icon.ico").read_bytes()
    _r, kind, n = struct.unpack("<HHH", ico[:6])
    assert kind == 1 and n == 7
    assert Image.open(ROOT / "assets" / "icon.ico").info["sizes"] == {(s, s) for s in (16, 24, 32, 48, 64, 128, 256)}
    assert Image.open(ROOT / "assets" / "icon.png").size == (256, 256)
    for ext in ("browser_extension", "browser_extension_firefox"):
        for s in (16, 32, 48, 128):
            assert Image.open(ROOT / ext / "icons" / f"icon{s}.png").size == (s, s)


def test_the_icons_are_made_again_from_the_logo(tmp_path):
    """make_icons writes every file from logo.svg – run on a copy, the files come out the same sizes and look."""
    import importlib.util
    import shutil
    spec = importlib.util.spec_from_file_location("make_icons", ROOT / "scripts" / "make_icons.py")
    mk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mk)
    app = tmp_path / "app"
    (app / "assets").mkdir(parents=True)
    shutil.copy(ROOT / "assets" / "logo.svg", app / "assets" / "logo.svg")
    (app / "browser_extension" / "icons").mkdir(parents=True)
    out = mk.main(app)
    assert {p.name for p in out} >= {"icon.ico", "icon.png", "icon16.png", "icon128.png"}
    a = Image.open(app / "assets" / "icon.png").convert("RGBA").resize((32, 32))
    b = Image.open(ROOT / "assets" / "icon.png").convert("RGBA").resize((32, 32))
    diff = sum(abs(x - y) for pa, pb in zip(a.getdata(), b.getdata()) for x, y in zip(pa, pb))
    assert diff / (32 * 32 * 4) < 4                                  # (the committed icons match the logo)


def test_the_side_bar_shows_the_logo_and_the_name(settings, tmp_path):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841
    from udp import APP_NAME
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    db = Database(tmp_path / "w.db")
    m = DownloadManager(settings, db)
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    try:
        assert w.brand_name.text() == APP_NAME and not w.brand_logo.pixmap().isNull()
        assert not w.windowIcon().isNull()
    finally:
        w.close()
        m.shutdown() if hasattr(m, "shutdown") else None
