"""First public release (7 Dec 2026, the owner): no other programs' names in Settings, the Editor marked Beta with a
note that can be hidden for good, the copyright holder in the About box."""
from PySide6.QtWidgets import QDialog, QTabBar, QWidget

from udp import AUTHOR, COPYRIGHT, ISSUES_PAGE, config

from .test_phase34 import app, pump  # noqa: F401  (the shared Qt fixture; settings: conftest)


def test_settings_say_what_copied_links_do_without_other_programs_names(app, settings):  # noqa: F811
    from udp.gui.settings_dialog import SettingsDialog
    d = SettingsDialog(settings)
    texts = [d.clip_target.itemText(i) for i in range(d.clip_target.count())]
    assert texts == ["Collect them quietly in the Link Grabber", "Ask each time (open Add download)"]
    assert [d.clip_target.itemData(i) for i in range(2)] == ["grabber", "dialog"]
    assert not any(w in " ".join(texts) for w in ("IDM", "JDownloader"))
    d.deleteLater()


def test_the_editor_is_marked_beta_and_its_note_can_be_hidden_for_good(app, settings, monkeypatch):  # noqa: F811
    from udp.gui.video_editor import VideoPage
    saved = []
    monkeypatch.setattr(config, "save", lambda s, *a, **k: saved.append(s.editor_beta_note))
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url, *a, **k: opened.append(url))
    vp = VideoPage(QWidget(), settings)
    vp.resize(1300, 700)
    vp.show()
    i = vp.tabs.indexOf(vp.editor_box)
    assert vp.tabs.tabText(i) == "Editor" and vp.tabs.tabBar().tabButton(i, QTabBar.RightSide) is \
        vp.beta_pill and vp.beta_pill.text() == "BETA"
    vp.tabs.setCurrentWidget(vp.editor_box)
    pump(app, 0.05)
    assert vp.beta_note.isVisible() and vp.tabs.cornerWidget() is vp.beta_note    # (no height of its own)
    vp.tabs.setCurrentWidget(vp.quick)
    assert not vp.beta_note.isVisible()                            # (only with the Editor)
    vp.tabs.setCurrentWidget(vp.editor_box)
    vp.beta_report_b.click()
    assert opened == [ISSUES_PAGE]
    for w in (vp.beta_pill.toolTip(), vp.beta_report_b.toolTip(), vp.beta_close_b.toolTip()):
        assert len(w) <= 45
    vp.beta_close_b.click()
    assert not vp.beta_note.isVisible() and settings.editor_beta_note is False and saved == [False]
    vp2 = VideoPage(QWidget(), settings)                           # (next time: no note, the badge stays)
    vp2.show()
    vp2.tabs.setCurrentWidget(vp2.editor_box)
    assert not vp2.beta_note.isVisible() and vp2.beta_pill.text() == "BETA"
    vp.deleteLater()
    vp2.deleteLater()


def test_the_about_box_names_the_copyright_holder(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from .test_phase95 import _close, _window
    assert AUTHOR == "Tanmoy Khatua" and COPYRIGHT == "© 2026 Tanmoy Khatua"
    w = _window(app, settings, tmp_path)
    try:
        monkeypatch.setattr(QDialog, "exec", lambda box: 0)
        w._about()
        texts = " ".join(lbl.text() for lbl in w._about_box.findChildren(__import__(
            "PySide6.QtWidgets", fromlist=["QLabel"]).QLabel))
        assert COPYRIGHT in texts and "github.com/rangvo/rangvo" in texts
    finally:
        _close(w)


# ------------------------------------------------------------------ the program file is Rangvo.exe
class _FakeReg:
    """Just enough of winreg for system.refresh_links / associate_torrents / set_autostart."""
    HKEY_CURRENT_USER, KEY_SET_VALUE, KEY_ALL_ACCESS, REG_SZ = 1, 2, 3, 1

    def __init__(self):
        self.keys: dict[str, dict] = {}

    class _K:
        def __init__(self, reg, path):
            self.reg, self.path = reg, path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, _root, path, *_a):
        if path not in self.keys:
            raise FileNotFoundError(path)
        return self._K(self, path)

    def CreateKey(self, _root, path):
        self.keys.setdefault(path, {})
        return self._K(self, path)

    def QueryValueEx(self, k, name):
        if name not in self.keys[k.path]:
            raise FileNotFoundError(name)
        return self.keys[k.path][name], 1

    def SetValueEx(self, k, name, _r, _t, value):
        self.keys[k.path][name] = value

    def DeleteValue(self, k, name):
        self.keys[k.path].pop(name)


def test_links_naming_the_old_program_file_follow_it_to_rangvo_exe(monkeypatch):
    import sys

    from udp import system
    reg = _FakeReg()
    run = r"Software\Microsoft\Windows\CurrentVersion\Run"
    cmd = r"Software\Classes\UniversalDownloaderPro.torrent\shell\open\command"
    old = r'"C:\Users\x\AppData\Local\Programs\Rangvo\UniversalDownloaderPro.exe"'
    reg.keys[run] = {"UniversalDownloaderPro": old + " --minimized"}
    reg.keys[cmd] = {"": old + ' "%1"'}
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(system, "IS_WIN", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Users\x\AppData\Local\Programs\Rangvo\Rangvo.exe")
    assert system.refresh_links() == ["start with Windows", "magnet / .torrent"]
    assert reg.keys[run]["UniversalDownloaderPro"].endswith('Rangvo\\Rangvo.exe" --minimized')
    assert "Rangvo.exe" in reg.keys[cmd][""] and "UniversalDownloaderPro.exe" not in reg.keys[cmd][""]
    assert system.refresh_links() == []                               # (already right: nothing touched)
    reg.keys.pop(run)
    reg.keys.pop(cmd)
    assert system.refresh_links() == []                               # (never set: never set now either)


def test_the_build_makes_rangvo_exe():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    bat = (root / "build_exe.bat").read_text(encoding="utf-8")
    assert 'set "NAME=Rangvo"' in bat and "--name %NAME% ^" in bat and "dist\\%NAME%\\%NAME%.exe" in bat
    assert "--name UniversalDownloaderPro" not in bat
    assert '"%~dp0Rangvo.exe" --cli' in (root / "udp.bat").read_text(encoding="utf-8")
