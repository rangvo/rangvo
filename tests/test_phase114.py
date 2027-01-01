"""Phase 114 – Restore v2: old prints done right (CPU only, nothing invented).

Small synthetic pictures only (nothing personal). The engine parts are tested on their own (`udp/photo_print.py`), the
whole job with the tiny fake models of Phase 113 (tests/data/photo), and the screen's crop tool end to end."""
import os
import time
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

DATA = Path(__file__).parent / "data" / "photo"
needs_fakes = pytest.mark.skipif(not (DATA / "gfpgan-v1.4.onnx").exists(),
                                 reason="the fake photo models aren't here (scripts/make_photo_test_models.py)")


def wait(app, cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    app.processEvents()
    return cond()


@pytest.fixture()
def fakes(tmp_path, monkeypatch):
    import json
    import shutil
    folder = tmp_path / "models" / "photo"
    shutil.copytree(DATA, folder)
    monkeypatch.setenv("RANGVO_PHOTO_MODELS", str(folder))
    monkeypatch.setenv("UDP_PHOTO_MANIFEST", str(folder / "models.json"))
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "appdata"))
    from udp import photo_enhance, photo_models
    man = json.loads((folder / "models.json").read_text())
    monkeypatch.setattr(photo_models, "FILES", {k: (v["bytes"], v["sha256"]) for k, v in man.items()})
    monkeypatch.setattr(photo_models, "lama_path", lambda: folder / "fake-lama.onnx")
    monkeypatch.setattr(photo_models, "private", lambda: {})
    return folder, photo_enhance, photo_models


def _save(img, path, **kw):
    from PIL import Image
    Image.fromarray(img).save(path, **kw)
    return str(path)


def _paper(w, h, seed=1, grain=3.0):
    """A smooth print-like picture: a soft gradient with fine grain."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w]
    base = 120 + 50 * np.sin(x / w * 3.1) * np.cos(y / h * 2.3)
    img = base[:, :, None] + rng.normal(0, grain, (h, w, 1))
    return np.clip(np.repeat(img, 3, 2), 0, 255).astype(np.uint8)


def _textured(w, h, seed=1):
    return np.random.default_rng(seed).integers(40, 215, (h, w, 3)).astype(np.uint8)


# ------------------------------------------------------------------ dust & specks
def test_specks_are_found_but_not_edges_or_a_catch_light():
    import cv2
    from udp import photo_print as pp
    img = _paper(1200, 900)
    cv2.rectangle(img, (150, 150), (1050, 750), (25, 25, 25), 4)         # a real edge (a frame line)
    rng = np.random.default_rng(7)
    spots = []
    while len(spots) < 30:
        x, y = int(rng.integers(220, 980)), int(rng.integers(220, 680))
        if all(abs(x - a) + abs(y - b) > 40 for a, b in spots) and not (520 < x < 680 and 330 < y < 470):
            spots.append((x, y))
    for i, (x, y) in enumerate(spots):
        if i % 2:
            cv2.circle(img, (x, y), 2, (250, 250, 250), -1)              # white flakes (lost emulsion)
        else:
            cv2.circle(img, (x, y), 1, (20, 20, 20), -1)                 # dark dust
    # a face: eyes with a catch-light – real, never dust
    lm = np.array([[560, 400], [640, 400], [600, 440], [570, 470], [630, 470]], np.float64)
    for ex, ey in lm[:2]:
        cv2.circle(img, (int(ex), int(ey)), 9, (40, 40, 40), -1)
        cv2.circle(img, (int(ex) + 2, int(ey) - 2), 2, (250, 250, 250), -1)
    faces = [{"box": np.array([530, 340, 670, 500], np.float64), "lm": lm}]
    mask, count = pp.specks(img, faces)
    found = sum(1 for x, y in spots if mask[y - 1:y + 2, x - 1:x + 2].any())
    assert found >= 27, (found, count)                                    # ≥ 90 % found
    edge = np.zeros(mask.shape, np.uint8)
    cv2.rectangle(edge, (150, 150), (1050, 750), 255, 4)
    assert not (mask[edge > 0]).any()                                     # none on the drawn edge
    for ex, ey in lm[:2]:
        assert not mask[int(ey) - 12:int(ey) + 12, int(ex) - 12:int(ex) + 12].any()   # catch-lights kept
    small, big = pp.split_by_size(mask, 6)
    assert small.any() and np.array_equal(cv2.max(small, big), mask)


# ------------------------------------------------------------------ is it a print?
def test_the_print_decision():
    from udp import photo_print as pp
    img = _paper(1600, 1200)
    modern = pp.print_signs(img, 0.0, 10, False)
    assert not modern["is_print"]
    assert pp.print_signs(img, 0.0, 10, True)["is_print"]                 # cut out of a table / sleeve photo
    assert pp.print_signs(img, 0.025, 10, False)["is_print"]              # scratches ≥ 2 %
    assert pp.print_signs(img, 0.0, 400, False)["is_print"]               # dusty (≥ 150 specks per MP)
    dark = (img // 3).astype(np.uint8)                                    # a night photo's noise isn't dust
    assert not pp.print_signs(dark, 0.0, 400, False)["is_print"]


@needs_fakes
def test_small_damage_on_a_print_is_repaired_and_a_modern_photo_is_not_a_print(fakes, tmp_path):
    import cv2
    _folder, pe, _pm = fakes
    img = _paper(900, 700, grain=2.0)
    for i in range(12):                                                   # a few specks: far below 2 %
        cv2.circle(img, (100 + 60 * i, 200 + 15 * (i % 3)), 2, (250, 250, 250), -1)
    src = _save(img, tmp_path / "p.png")
    framed = [[0, 0], [899, 0], [899, 699], [0, 699]]                     # the user says: this is the print
    meta = pe.job(src, str(tmp_path / "a"), corners=framed)
    assert meta["print"]["is_print"] and meta["old"] and meta["repaired"] and meta["damage_share"] < 0.02
    assert meta["framed_by"] == "you" and "print cropped" in pe.Stages(str(tmp_path / "a")).describe().lower()
    st = pe.Stages(str(tmp_path / "a"))
    fixed = st.render({"strength": 0, "colour": False}, 1)
    left = st.render({"strength": 0, "colour": False, "repair": False}, 1)
    assert fixed.shape == left.shape
    assert fixed.astype(int).max() < left.astype(int).max()               # the white flakes are gone
    meta2 = pe.job(src, str(tmp_path / "b"), crop=False)                  # the same picture as a modern photo
    assert not meta2["print"]["is_print"] and not meta2["old"] and not meta2["repaired"]


# ------------------------------------------------------------------ grain is not sharpness
def test_a_grainy_soft_face_is_rebuilt_and_grain_isnt_counted_as_detail():
    import cv2
    from udp import photo_enhance as pe
    from udp import photo_print as pp
    rng = np.random.default_rng(4)
    sharp = rng.integers(60, 200, (512, 512, 3)).astype(np.uint8)
    sharp = cv2.GaussianBlur(sharp, (0, 0), 1.0)
    soft = cv2.GaussianBlur(sharp, (0, 0), 3.0)
    grainy = np.clip(soft.astype(float) + rng.normal(0, 9, (512, 512, 1)), 0, 255).astype(np.uint8)
    noise = pp.face_noise(grainy)
    assert noise > 4
    v1 = pe.face_gain(sharp, grainy)                                     # v1: grain counted as sharpness
    v2 = pp.face_detail_gain(sharp, grainy, noise)
    assert v1 < 1.15 <= v2                                               # v1 skipped it ("already sharp"), v2 rebuilds
    blurrier = cv2.GaussianBlur(soft, (0, 0), 8.0)
    assert pp.face_detail_gain(blurrier, grainy, noise) < 0.8            # a model that blurs it: left alone


# ------------------------------------------------------------------ stains
def test_a_yellow_stain_is_evened_out_and_the_texture_stays():
    import cv2
    from udp import photo_print as pp
    rng = np.random.default_rng(5)
    tex = cv2.GaussianBlur(rng.integers(30, 220, (600, 800)).astype(np.uint8), (0, 0), 1.2)
    img = np.repeat(tex[:, :, None], 3, 2)                                # a black-and-white print
    stain = np.zeros((600, 800), np.float32)
    cv2.circle(stain, (300, 300), 140, 1.0, -1)
    stain = cv2.GaussianBlur(stain, (0, 0), 25)[:, :, None]
    stained = np.clip(img * (1 - stain * np.array([0.0, 0.12, 0.45])), 0, 255).astype(np.uint8)  # yellow-brown
    assert pp.is_mono(stained) and pp.has_stains(stained)
    assert not pp.has_stains(img)                                         # a clean print isn't re-toned
    out = pp.mono_tone(stained)
    lab_in = cv2.cvtColor(stained, cv2.COLOR_RGB2LAB).astype(int)
    lab_out = cv2.cvtColor(out, cv2.COLOR_RGB2LAB).astype(int)
    assert np.abs(lab_out[300, 300, 1:] - lab_out[40, 40, 1:]).max() <= 2       # stain colour evened out
    assert np.abs(lab_in[300, 300, 1:] - lab_in[40, 40, 1:]).max() >= 10        # (it was there)

    def fine(a):
        g = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY).astype(np.float32)
        return g - cv2.GaussianBlur(g, (0, 0), 2)
    d = np.abs(fine(out)[250:350, 250:350] - fine(img)[250:350, 250:350]).mean()
    assert d < 2.0, d                                                     # the detail under the stain is kept


# ------------------------------------------------------------------ faded colours: white balance from the faces
def test_grey_faded_faces_give_a_warm_balance_and_natural_skin_none():
    import cv2
    from udp import photo_print as pp
    lm = np.array([[160, 150], [240, 150], [200, 190], [170, 230], [230, 230]], np.float64)
    face = {"box": np.array([120, 90, 280, 280], np.float64), "lm": lm}

    def with_skin(rgb):
        img = np.full((400, 400, 3), 128, np.uint8)
        cv2.ellipse(img, (200, 190), (75, 95), 0, 0, 360, rgb, -1)
        return img
    faded = with_skin((150, 152, 150))                                    # grey-green faces (his family print)
    g = pp.skin_balance(faded, [face])
    assert g is not None and g[0] > 1.05 and g[2] < 0.95                  # warmer: more red, less blue
    out = (pp.apply_gains(faded[200:201, 200:201] / 255, g) * 255).round().astype(np.uint8)
    lab = cv2.cvtColor(out, cv2.COLOR_RGB2LAB).astype(int)[0, 0]
    hue = np.degrees(np.arctan2(lab[2] - 128, lab[1] - 128))
    assert pp.SKIN_HUE[0] <= hue <= pp.SKIN_HUE[1]                        # skin coloured again
    assert pp.skin_balance(with_skin((200, 150, 120)), [face]) is None    # natural skin: nothing to do
    assert pp.skin_balance(faded, []) is None                             # no face: no guess


@needs_fakes
def test_a_faded_print_is_balanced_only_when_it_is_a_print(fakes, tmp_path, monkeypatch):
    import cv2
    _folder, pe, _pm = fakes
    img = _paper(700, 600, grain=1.0)
    for i, c in enumerate([(200, 60, 60), (60, 170, 70), (220, 200, 50), (70, 90, 200)]):   # a colour print …
        cv2.rectangle(img, (20 + 170 * i, 20), (160 + 170 * i, 150), c, -1)
    img[:, :, 2] = np.clip(img[:, :, 2].astype(int) + 25, 0, 255)         # … gone cyan-blue
    img[:, :, 0] = np.clip(img[:, :, 0].astype(int) - 25, 0, 255)
    cv2.ellipse(img, (350, 300), (90, 115), 0, 0, 360, (140, 150, 152), -1)
    lm = np.array([[310, 270], [390, 270], [350, 310], [318, 350], [382, 350]], np.float64)
    box = np.array([250, 180, 450, 420], np.float64)
    monkeypatch.setattr(pe, "find_faces", lambda _m, _i: [{"box": box, "lm": lm, "score": 0.99}])
    src = _save(img, tmp_path / "faded.png")
    meta = pe.job(src, str(tmp_path / "p"), corners=[[0, 0], [699, 0], [699, 599], [0, 599]])
    assert meta["old"] and meta.get("balanced") and not meta["one_tone"]
    assert "faded colours balanced" in pe.Stages(str(tmp_path / "p")).describe().lower()
    meta2 = pe.job(src, str(tmp_path / "m"), crop=False)                  # not a print: never re-balanced
    assert not meta2["old"] and not meta2.get("balanced")


# ------------------------------------------------------------------ a damaged eye
def test_one_damaged_eye_is_rebuilt_from_the_other_and_two_good_eyes_are_left():
    import cv2
    from udp import photo_print as pp
    face = np.full((512, 512, 3), 170, np.uint8)
    for cx, cy in pp.EYES_512:
        cv2.ellipse(face, (cx, cy), (34, 16), 0, 0, 360, (240, 235, 230), -1)
        cv2.circle(face, (cx + 4, cy), 12, (50, 35, 30), -1)               # both look a little to the right
    em, bad = pp.eye_damage(face)
    assert em is None and bad == -1                                       # two good eyes: nothing to do
    hurt = face.copy()
    bx, by = pp.EYES_512[1]
    cv2.circle(hurt, (bx, by), 30, (250, 250, 250), 3)                    # a ring of lost emulsion on one eye
    cv2.line(hurt, (bx - 40, by - 20), (bx + 30, by + 25), (20, 20, 20), 2)
    em, bad = pp.eye_damage(hurt)
    assert em is not None and bad == 1
    fixed = pp.mirror_eye(hurt, em, bad)
    assert np.abs(fixed.astype(int) - face.astype(int))[by - 40:by + 40, bx - 50:bx + 50].mean() < \
        np.abs(hurt.astype(int) - face.astype(int))[by - 40:by + 40, bx - 50:bx + 50].mean() / 2
    g = cv2.cvtColor(fixed, cv2.COLOR_RGB2GRAY).astype(np.float32)
    px, _py = pp._pupil(g, bx, by)
    assert px > bx                                                        # the same gaze (not a mirrored one)


# ------------------------------------------------------------------ the print's frame
def test_a_print_on_a_table_is_found_cut_out_and_straightened():
    import cv2
    from udp import photo_print as pp
    table = np.zeros((900, 1200, 3), np.uint8)
    table[:] = (70, 55, 45)
    printed = _paper(700, 500, 3, grain=2.0)
    printed = cv2.copyMakeBorder(printed, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=(235, 230, 215))
    h, w = printed.shape[:2]
    src = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    dst = np.float32([[260, 170], [1000, 200], [985, 750], [245, 720]])
    M = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(printed, M, (1200, 900))
    m = cv2.warpPerspective(np.full((h, w), 255, np.uint8), M, (1200, 900)) > 0
    table[m] = warped[m]
    c = pp.find_print(table)
    assert c is not None and np.abs(c - dst).max() < 12, c
    out = pp.crop_print(table, c)
    assert abs(out.shape[1] / out.shape[0] - w / h) < 0.05                 # upright, its own shape
    assert pp.find_print(_textured(300, 220)) is None                     # random texture is never "a print"
    assert pp.find_print(_paper(1200, 900)) is None                       # a full-frame print: nothing to cut


@needs_fakes
def test_crop_corners_whole_photo_and_bad_corners(fakes, tmp_path):
    _folder, pe, _pm = fakes
    src = _save(_paper(800, 600), tmp_path / "p.png")
    meta = pe.job(src, str(tmp_path / "a"), corners=[[100, 50], [700, 50], [700, 550], [100, 550]])
    assert meta["size"] == [600 - 2 * 3, 500 - 2 * 3]                    # the cut print (its edge line trimmed)
    assert meta["framed"] == [[100.0, 50.0], [700.0, 50.0], [700.0, 550.0], [100.0, 550.0]]
    st = pe.Stages(str(tmp_path / "a"))
    assert st.before(1).shape[:2] == (meta["size"][1], meta["size"][0])   # Before is the cut print too
    meta2 = pe.job(src, str(tmp_path / "b"), crop=False)
    assert meta2["size"] == [800, 600] and meta2["framed"] is None and meta2["crop"] is False
    with pytest.raises(pe.EnhanceError, match="corners"):
        pe.job(src, str(tmp_path / "c"), corners=[[0, 0], [5, 0], [5, 5], [0, 5]])
    corners, found = pe.propose_corners(_paper(800, 600))
    assert not found and corners[0][0] > 0 and corners[2][0] < 799        # nothing found: the frame, pulled in


@needs_fakes
def test_enhance_passes_the_crop_to_the_helper(fakes, tmp_path, monkeypatch):
    _folder, pe, _pm = fakes
    from udp import pdf_jobs
    seen = {}
    monkeypatch.setattr(pdf_jobs, "run", lambda *a, **k: seen.update(k) or {"ok": True})
    pe.enhance("x.jpg", str(tmp_path), corners=[(1, 2), (3, 2), (3, 4), (1, 4)])
    assert seen["corners"] == [[1.0, 2.0], [3.0, 2.0], [3.0, 4.0], [1.0, 4.0]] and "crop" not in seen
    seen.clear()
    pe.enhance("x.jpg", str(tmp_path), crop=False)
    assert seen["crop"] is False and "corners" not in seen


def test_old_stage_caches_are_made_again():
    from udp import photo_enhance as pe
    assert pe.STAGE_VERSION == 2                                          # (Phase 114: 113's caches are rebuilt)


# ------------------------------------------------------------------ the screen: the crop tool
@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


@needs_fakes
def test_the_crop_tool_sets_corners_enhances_again_and_whole_photo(app, settings, fakes, tmp_path):
    from PySide6.QtCore import QPointF
    from udp.gui import ready
    from udp.gui.photo_enhance_page import PhotoEnhancePage
    en = PhotoEnhancePage(settings)
    en.resize(1366 - 230, 768 - 120)
    en.show()
    src = _save(_paper(800, 600), tmp_path / "p.png")
    en.open_path(src)
    assert wait(app, lambda: en.view.original is not None)
    assert wait(app, lambda: ready.waiting(en.whole_b))                    # nothing cut: Whole photo unavailable
    en.enhance()
    assert wait(app, lambda: en.stages is not None, 60), en.line.text()
    en.adjust_b.setChecked(True)
    app.processEvents()
    assert en.adjust.geometry().right() <= en.width()                     # fits 1366 × 768
    pos = {b: b.mapTo(en, b.rect().topLeft()) for b in (en.crop_b, en.whole_b, en.enhance_b, en.save_b)}
    en.crop_b.setChecked(True)                                            # Crop: the uncut photo with four corners
    assert wait(app, lambda: en.view.cropping, 10), en.line.text()
    assert en.view.out_size() == (800, 600)
    # Esc leaves things as they were
    en._escape()
    assert not en.view.cropping and not en.crop_b.isChecked() and en.stages is not None and not en._running
    en.crop_b.setChecked(True)
    assert wait(app, lambda: en.view.cropping, 10)
    v = en.view
    target = [[100, 60], [700, 60], [700, 540], [100, 540]]
    for i, (x, y) in enumerate(target):                                   # drag each corner onto the print
        start = v._crop_screen()[i]
        v._corner = i
        v._drag = "corner"
        v._last = start
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QMouseEvent
        to = v.to_screen(QPointF(x, y))
        v.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, to, to, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseReleaseEvent(None)
    assert all(abs(a - b) < 1.5 for c, t in zip(v.crop, target) for a, b in zip(c, t)), v.crop
    first = str(en.stages.folder)
    en._enter()                                                           # Enter: use them – enhanced again
    assert not v.cropping
    assert wait(app, lambda: not en._running and en.stages is not None and str(en.stages.folder) != first, 60), \
        en.line.text()
    assert en.stages.meta["framed_by"] == "you" and abs(en.stages.meta["size"][0] - 600) <= 8
    assert "print cropped" in en.line.text().lower()
    assert wait(app, lambda: not ready.waiting(en.whole_b))
    for b, p in pos.items():
        assert b.mapTo(en, b.rect().topLeft()) == p                       # buttons never move
    en.whole_b.click()                                                    # back to the uncut photo
    assert wait(app, lambda: not en._running and en.stages is not None and not en.stages.meta.get("framed"), 60)
    assert en.stages.meta["size"] == [800, 600] and wait(app, lambda: ready.waiting(en.whole_b))
    en.close()


@needs_fakes
def test_crop_before_enhance_is_used_by_enhance(app, settings, fakes, tmp_path):
    from udp.gui import ready
    from udp.gui.photo_enhance_page import PhotoEnhancePage
    en = PhotoEnhancePage(settings)
    en.resize(1000, 600)
    en.show()
    src = _save(_paper(800, 600), tmp_path / "p.png")
    en.open_path(src)
    assert wait(app, lambda: en.view.original is not None)
    en.adjust_b.setChecked(True)
    en._crop_key()                                                        # C
    assert wait(app, lambda: en.view.cropping, 10)
    en.view.crop = [[50, 50], [750, 50], [750, 550], [50, 550]]
    en._enter()
    assert "press Enhance" in en.line.text() and en.stages is None and wait(app, lambda: not ready.waiting(en.whole_b))
    en.enhance()
    assert wait(app, lambda: en.stages is not None, 60), en.line.text()
    assert en.stages.meta["framed"] == [[50.0, 50.0], [750.0, 50.0], [750.0, 550.0], [50.0, 550.0]]
    en.open_path(src)                                                     # another open: the finder decides again
    assert en._crop_want is None and not en._crop_off
    en.close()
