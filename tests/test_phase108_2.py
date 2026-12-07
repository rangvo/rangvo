# ruff: noqa: F811  (the Phase 85 fixtures, imported by name, are the test arguments)
"""Phase 108.2 / 108.3 – the Quick edit screen: the Source and Noise menus on "Fix colour & light", and
"Save each enhanced…" (every clip corrected and cleaned as its own file), the Look row. Driven like a user
(udp/gui/quick_edit.py)."""
import os

import pytest

from udp import vcomp, venhance

from .test_phase85 import _until, qapp_85, quick  # noqa: F401  (the Phase 85 Qt app and Quick edit tab)
from .test_phase108 import needs_ffmpeg, write_clip

pytestmark = [needs_ffmpeg, pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    venhance._SEEN.clear()


def test_the_menus_wait_for_the_tick_and_say_what_was_picked(qapp_85, quick):
    q = quick
    row = q.rows["colour"]
    row.tick.setChecked(False)
    assert not row.choice.isEnabled() and not row.choice2.isEnabled()
    row.tick.setChecked(True)
    assert row.choice.isEnabled() and row.choice2.isEnabled()
    assert q.steps()["colour"] == {"source": "auto", "noise": "auto", "best": False}
    row.choice.setCurrentText("Sony S-Log3")
    row.choice2.setCurrentText("Strong")
    assert q.steps()["colour"] == {"source": "slog3", "noise": "strong", "best": False}
    row.choice2.setCurrentText("Best")
    assert q.steps()["colour"] == {"source": "slog3", "noise": "auto", "best": True}
    row.choice.setCurrentText("Standard (Rec.709)")
    assert q.steps()["colour"]["source"] == "rec709"
    assert len(row.choice.toolTip()) <= 45 and len(row.choice2.toolTip()) <= 45
    assert q.each_b.toolTip() and len(q.each_b.toolTip()) <= 45


def test_make_my_video_on_log_and_a_change_makes_it_out_of_date(qapp_85, quick, tmp_path):
    q = quick
    src = write_clip(str(tmp_path / "log.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    q.add_files([src])
    q.choose_purpose("look")
    for k in ("steady", "voice", "loud"):
        q.rows[k].tick.setChecked(False)
    q.rows["colour"].choice.setCurrentText("Sony S-Log3")
    q.make_b.click()
    assert _until(qapp_85, lambda: q.result is not None and not q._busy, 240)
    assert "Log → Rec.709 (Sony S-Log3)" in q.done_list.text()
    # Before is the original Log, not the enhanced copy (both sides were the same before this was fixed)
    assert _until(qapp_85, lambda: q.compare.before is not None and q.compare.after is not None, 60)

    def spread(img):
        from PySide6.QtGui import QColor
        w, h = img.width(), img.height()
        lum = [QColor(img.pixel(int(w * x / 20), int(h * y / 20))).value() for x in range(1, 20) for y in range(1, 20)]
        return max(lum) - min(lum)
    assert spread(q.compare.after) > spread(q.compare.before) + 20               # (the flat Log made contrasty)
    q.rows["colour"].choice2.setCurrentText("Strong")                       # (a change: the result is out of date)
    assert q.result is None and not q.save_b.isEnabled()


def test_save_each_enhanced_one_file_per_clip_never_over_anything(qapp_85, quick, tmp_path):
    q = quick
    a = write_clip(str(tmp_path / "log.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    b = write_clip(str(tmp_path / "noisy.mp4"), "rec709", noise=7.0, bits=8)
    assert not q.each_b.isEnabled()                                          # (no video yet)
    q.add_files([a, b])
    q.rows["colour"].tick.setChecked(False)
    assert not q.each_b.isEnabled()                                          # (colour not ticked)
    q.rows["colour"].tick.setChecked(True)
    assert q.each_b.isEnabled()
    out = tmp_path / "out"
    out.mkdir()
    q.save_each(str(out))
    assert _until(qapp_85, lambda: not q._busy, 300)
    made = sorted(os.listdir(out))
    assert made == ["log (enhanced).mp4", "noisy (enhanced).mp4"]
    for f in made:
        assert venhance.probe(str(out / f))["transfer"] == "bt709"
    text = q.done_list.text()
    assert "log.mkv: Log → Rec.709" in text and "Noise cleaned" in text.split("noisy.mp4:")[1]
    first = {f: (os.path.getsize(out / f), os.path.getmtime(out / f)) for f in made}
    q.save_each(str(out))                                                    # (again: new names, old ones kept)
    assert _until(qapp_85, lambda: not q._busy, 300)
    assert {"log (enhanced 2).mp4", "noisy (enhanced 2).mp4"} <= set(os.listdir(out))
    assert all((os.path.getsize(out / f), os.path.getmtime(out / f)) == first[f] for f in made)


def test_stop_leaves_no_half_file(qapp_85, quick, tmp_path):
    q = quick
    a = write_clip(str(tmp_path / "log.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    q.add_files([a])
    q.rows["colour"].tick.setChecked(True)
    out = tmp_path / "out"
    out.mkdir()
    q.save_each(str(out))
    q.stop_work()                                                            # (Stop pressed at once)
    assert _until(qapp_85, lambda: not q._busy, 120)
    assert os.listdir(out) == []
    assert q.status.text().startswith("Stopped")


def test_help_and_tips_explain_the_new_choices():
    from udp import app_keys
    tips = app_keys.TIPS["quick"]
    for start in ("Fix colour & light – the real colours back", "Look – a style", "Source – Auto",
                  "Noise – Auto", "Save each enhanced…"):
        line = next((t for t in tips if t.startswith(start)), "")
        assert line and len(line) <= 300, start


def test_the_look_row_needs_the_colour_step_and_reaches_the_result(qapp_85, quick, tmp_path):
    q = quick
    q.rows["colour"].tick.setChecked(False)
    assert not q.rows["style"].isEnabled()
    q.rows["colour"].tick.setChecked(True)
    assert q.rows["style"].isEnabled() and not q.rows["style"].tick.isChecked()     # (natural by default)
    assert q.rows["style"].choice.toolTip() == "Look"
    q.rows["style"].tick.setChecked(True)
    q.rows["style"].choice.setCurrentText("Film")
    assert q.steps()["style"] == "Film"
    src = write_clip(str(tmp_path / "phone.mp4"), "rec709", noise=1.0, bits=8)
    q.add_files([src])
    for k in ("steady", "voice", "loud"):
        q.rows[k].tick.setChecked(False)
    q.make_b.click()
    assert _until(qapp_85, lambda: q.result is not None and not q._busy, 240)
    text = q.done_list.text()
    assert "Look: Film" in text and "Film grain and highlight glow" in text and "Sharpened" in text
