"""Phase 124.5 – the private plug-ins folder hook (udp/plugins.py)."""
import sys
import textwrap

from udp import plugins

GOOD = textwrap.dedent('''
    KEY = "demo"
    LABEL = "Demo page"
    ICON = "camera-outline"
    DESC = "A page from the private folder."

    def make_page(window):
        from PySide6.QtWidgets import QLabel
        return QLabel("demo for " + str(window))
''')


def _folder(tmp_path, monkeypatch, **subs):
    base = tmp_path / "private_plugins"
    for name, code in subs.items():
        (base / name).mkdir(parents=True)
        (base / name / "rangvo_plugin.py").write_text(code, encoding="utf-8")
    monkeypatch.setenv(plugins.ENV, str(base))
    return base


def test_plugin_found_added_to_menu_and_page_made(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QLabel
    QApplication.instance() or QApplication([])
    _folder(tmp_path, monkeypatch, demo=GOOD)
    found = [p for p in plugins.discover() if p.key == "plugin:demo"]
    assert len(found) == 1 and found[0].label == "Demo page"
    nav = [("DOWNLOAD", [("downloads", "Downloads", "download", "")])]
    plugins.extend_nav(nav, found)
    plugins.extend_nav(nav, found)                         # twice = still one PRIVATE heading
    assert [g for g, _ in nav] == ["DOWNLOAD", "PRIVATE"]
    assert nav[1][1] == [("plugin:demo", "Demo page", "camera-outline", "A page from the private folder.")]
    w = plugins.make_page(found, "plugin:demo", "win")
    assert isinstance(w, QLabel) and w.text() == "demo for win"
    assert plugins.make_page(found, "plugin:other", "win") is None


def test_broken_plugin_is_skipped_not_fatal(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, broken="raise RuntimeError('boom')\n", nomake='KEY = "x"\nLABEL = "X"\n',
            demo=GOOD)
    keys = [p.key for p in plugins.discover()]
    assert "plugin:demo" in keys and "plugin:x" not in keys


def test_no_folder_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv(plugins.ENV, str(tmp_path / "missing"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)  # an installed copy never looks beside itself
    assert plugins.discover() == []
    nav = [("DOWNLOAD", [])]
    plugins.extend_nav(nav, [])
    assert nav == [("DOWNLOAD", [])]
