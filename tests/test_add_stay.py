"""30 Dec 2026 – after adding links: stay on the page (a bar says so, one button goes there) or open Downloads – his tick decides."""
import pytest

from udp import config
from udp.grabber import links_from_text
from udp.gui.add_dialog import AddDialog

from .test_night_free_copy import win  # noqa: F401
from .test_phase34 import app, pump  # noqa: F401

LINK = "http://127.0.0.1:9/file.zip"


@pytest.fixture
def here(win):  # noqa: F811
    win.m.stop_queue()
    win.next_bar.hide()
    return win


def add(w, a, text, tick=None):
    w.open_add_dialog(text)
    d = w._add_dialog
    assert isinstance(d, AddDialog)
    if tick is not None:
        d.go_there.setChecked(tick)
    d._accept(False)
    pump(a, 0.1)


def test_you_stay_and_the_bar_takes_you_there(here, app):  # noqa: F811
    assert not config.Settings().downloads_after_add
    add(here, app, LINK)
    assert here.current_page() == "library" and len(here.m.items) == 1
    bar = here.next_bar
    assert bar.isVisible() and bar.text.text() == "The download is added" and bar.timer.isActive()
    assert [b.isVisible() for b in bar.buttons] == [True, False, False]
    bar.buttons[0].click()
    assert here.current_page() == "downloads" and not bar.isVisible()
    add(here, app, LINK + "2\n" + LINK + "3")                            # (already there: nothing to say)
    assert here.current_page() == "downloads" and not bar.isVisible()


def test_the_tick_is_remembered(here, app):  # noqa: F811
    add(here, app, LINK, tick=True)
    assert here.current_page() == "downloads" and here.s.downloads_after_add
    here.show_page("library")
    here.open_add_dialog(LINK + "2")
    assert here._add_dialog.go_there.isChecked()
    here._add_dialog.go_there.setChecked(False)
    here._add_dialog.reject()                                            # (Cancel changes nothing)
    assert here.s.downloads_after_add and here.current_page() == "library"
    pump(app, 0.1)
    add(here, app, LINK + "3\n" + LINK + "4", tick=False)
    assert here.current_page() == "library" and here.next_bar.text.text() == "2 downloads are added"


def test_a_message_waiting_for_an_answer_is_not_covered(here, app):  # noqa: F811
    here.next_bar.notice("Something needs you", "Repair", lambda: None)
    add(here, app, LINK)
    assert here.next_bar.text.text() == "Something needs you" and "added" in here.statusBar().currentMessage()


def test_settings_has_the_same_tick(here, app):  # noqa: F811
    from udp.gui.settings_dialog import SettingsDialog
    d = SettingsDialog(here.s, here)
    assert not d.go_there.isChecked()
    d.go_there.setChecked(True)
    d._save_general(here.s)
    assert here.s.downloads_after_add


def test_the_link_grabber_follows_the_tick(here, app):  # noqa: F811
    for tick, page in ((False, "grabber"), (True, "downloads")):
        here.s.downloads_after_add = tick
        here.show_page("grabber")
        here.grabber.add_links(links_from_text(LINK + str(tick)))
        here.grabber.download(False)
        pump(app, 0.1)
        assert here.current_page() == page
