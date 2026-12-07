"""Phase D – Advanced colour tools: LUT import / strength, look presets, in a compact dialog."""
import os

import pytest

from udp import vcomp, vgrade
from udp.tools import ffmpeg_exe

from .test_phase85 import media, qapp_85  # noqa: F401
from .test_phase89 import _pick, _until, _video, editor  # noqa: F401

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))


def test_dialog_shows_every_look(qapp_85, editor):
    from udp.gui.advanced_color import AdvancedColorDialog
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    dlg = AdvancedColorDialog(ed)
    assert dlg.look_combo.count() == len(vgrade.LOOKS)
    dlg.close()


def test_lut_import_and_strength(qapp_85, editor, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from udp.gui.advanced_color import AdvancedColorDialog
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    n = 3
    cube = tmp_path / "x.cube"
    with open(cube, "w") as f:
        f.write(f"LUT_3D_SIZE {n}\n")
        for b in range(n):
            for gg in range(n):
                for r in range(n):
                    f.write(f"{r / 2} {gg / 2} {b / 2}\n")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(cube), ""))
    dlg = AdvancedColorDialog(ed)
    dlg._import_lut()
    assert ed.project.clip(v.id).grade.get("lut") == str(cube)
    # strength
    dlg.strength.setValue(50)
    _until(qapp_85, lambda: ed.project.clip(v.id).grade.get("lut_mix") == 0.5, 5)
    assert ed.project.clip(v.id).grade.get("lut_mix") == 0.5
    dlg.close()


def test_look_selection_clears_lut(qapp_85, editor):
    from udp.gui.advanced_color import AdvancedColorDialog
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    # put a look's key in place first via the dialog
    dlg = AdvancedColorDialog(ed)
    golden_idx = dlg.look_combo.findData("golden")
    dlg.look_combo.setCurrentIndex(golden_idx)
    dlg._on_look(None)
    g = ed.project.clip(v.id).grade
    assert g.get("look") == "golden"
    assert not g.get("lut")
    dlg.close()


def test_reset_clears_grade(qapp_85, editor):
    from udp.gui.advanced_color import AdvancedColorDialog
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    ed._grade_edit("exposure", 0.5, now=True)
    assert ed.project.clip(v.id).grade.get("exposure") == 0.5
    dlg = AdvancedColorDialog(ed)
    dlg._reset()
    assert ed.project.clip(v.id).grade == {}
    dlg.close()
