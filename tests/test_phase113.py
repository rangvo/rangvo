"""Phase 113 – the photo enhancer (Images → Enhance). Runs the real engine – and the helper process – with tiny fake
models from tests/data/photo (made by scripts/make_photo_test_models.py; a few hundred bytes each), so it needs no
590 MB download and no particular PC."""
import json
import os
import shutil
import threading
import time
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

DATA = Path(__file__).parent / "data" / "photo"
pytestmark = pytest.mark.skipif(not (DATA / "gfpgan-v1.4.onnx").exists(),       # (*.onnx never goes to GitHub)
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
    """The fake models as the app's photo models (also for the helper process: it inherits the environment)."""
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


def _textured(w, h, seed=1):
    """A sharp picture: fine random detail everywhere (hf_ratio well above the 'sharp' line)."""
    rng = np.random.default_rng(seed)
    base = rng.integers(40, 215, (h, w, 3)).astype(np.uint8)
    return base


def _soft(w, h, seed=2):
    import cv2
    img = _textured(w, h, seed)
    return cv2.GaussianBlur(img, (0, 0), 3)


def _save(img, path, **kw):
    from PIL import Image
    Image.fromarray(img).save(path, **kw)
    return str(path)


# ------------------------------------------------------------------ the engine
def test_a_sharp_photo_is_left_alone(fakes, tmp_path):
    _folder, pe, _pm = fakes
    src = _save(_textured(300, 220), tmp_path / "sharp.png")
    meta = pe.job(src, str(tmp_path / "c"))
    assert meta["detail"] is None and meta["scales"] == [1] and not meta["repaired"]
    st = pe.Stages(str(tmp_path / "c"))
    col = np.load(tmp_path / "c" / "b1.npy")
    assert np.array_equal(st.render({"strength": 0.0}), col)          # Strength 0 % = the colour-corrected original
    assert np.array_equal(st.render(), col)                           # nothing to add: only colour and light
    orig = np.load(tmp_path / "c" / "b0.npy")
    assert np.array_equal(st.render({"colour": False}), orig)
    assert "Already sharp" in st.describe()
    assert not st.can("detail") and not st.can("faces") and not st.can("repair")


def test_the_fast_colour_table_gives_the_exact_colours():
    from udp import photo_enhance as pe
    rng = np.random.default_rng(3)
    img = rng.integers(0, 256, (300, 400, 3), dtype=np.uint8)
    lut, _p = pe.colour_table(_soft(400, 300), False)
    x = img.reshape(-1, 3).astype(np.float64) * (32 / 255)          # the plain trilinear way, for comparison
    i0 = np.clip(np.floor(x).astype(int), 0, 31)
    f = x - i0
    ref = 0
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = ((f[:, 0] if dr else 1 - f[:, 0]) * (f[:, 1] if dg else 1 - f[:, 1])
                     * (f[:, 2] if db else 1 - f[:, 2]))[:, None]
                ref = ref + w * lut[i0[:, 0] + dr, i0[:, 1] + dg, i0[:, 2] + db]
    ref = np.clip(ref + 0.5, 0, 255).astype(np.uint8).reshape(img.shape)
    out = pe.apply_table(img, pe.lut_table(lut))
    assert np.abs(out.astype(int) - ref.astype(int)).max() <= 1


def test_tiles_join_without_seams(fakes):
    _folder, pe, _pm = fakes
    import cv2
    img = _soft(300, 260)
    sess = pe.Models(2).get("realesrgan-x4plus.onnx")
    whole = pe.run_tiles(sess, img, 1024)
    tiled = pe.run_tiles(sess, img, 96)
    assert whole.shape == tiled.shape == (1040, 1200, 3)
    assert np.abs(whole.astype(int) - tiled.astype(int)).max() <= 1
    near = cv2.resize(img, (1200, 1040), interpolation=cv2.INTER_NEAREST)   # (the fake model: nearest ×4)
    assert np.abs(near.astype(int) - whole.astype(int)).max() <= 1


def test_the_same_picture_with_one_thread_or_many(fakes, tmp_path):
    _folder, pe, _pm = fakes
    src = _save(_soft(500, 400), tmp_path / "soft.jpg", quality=95)
    pe.job(src, str(tmp_path / "a"), threads=1)
    pe.job(src, str(tmp_path / "b"), threads=4)
    a, b = pe.Stages(str(tmp_path / "a")).render(), pe.Stages(str(tmp_path / "b")).render()
    assert np.array_equal(a, b)


def test_a_soft_photo_gets_detail_and_the_sizes_it_can_have(fakes, tmp_path):
    _folder, pe, _pm = fakes
    src = _save(_soft(500, 400), tmp_path / "soft.jpg", quality=95)            # 0.2 MP: x4plus, 4× by default
    meta = pe.job(src, str(tmp_path / "c"))
    assert meta["detail"] == "x4plus" and meta["scales"] == [1, 2, 4] and meta["default_scale"] == 4
    st = pe.Stages(str(tmp_path / "c"))
    for s in (1, 2, 4):
        assert st.render(scale=s).shape == (400 * s, 500 * s, 3)
    assert pe.plan_scales(6000, 4000, 4) == [1]                    # 24 MP photo: no bigger result offered
    assert pe.plan_scales(3000, 2000, 2) == [1, 2]
    assert pe.default_scale([1, 2], 3.5, False) == 2


def test_strength_switches_and_size_remix_without_the_ai(fakes, tmp_path, monkeypatch):
    _folder, pe, _pm = fakes
    src = _save(_soft(400, 300), tmp_path / "soft.png")
    pe.job(src, str(tmp_path / "c"))

    def no_ai(*_a, **_k):
        raise AssertionError("the AI ran again")
    monkeypatch.setattr(pe.Models, "get", no_ai)
    monkeypatch.setattr(pe, "job", no_ai)
    st = pe.Stages(str(tmp_path / "c"))
    full = st.render({"strength": 1.0}, 2)
    half = st.render({"strength": 0.5}, 2)
    none = st.render({"strength": 0.0}, 2)
    off = st.render({"detail": False}, 2)
    assert not np.array_equal(full, half) and not np.array_equal(half, none)
    assert np.array_equal(none, off)
    # the screen asks for a part at screen size: the same pixels as the whole picture there
    part = st.render({"strength": 1.0}, 2, rect=(100, 80, 200, 150), view=(200, 150))
    assert np.abs(part.astype(int) - full[80:230, 100:300].astype(int)).mean() < 1.5
    small = st.render({"strength": 1.0}, 2, rect=(0, 0, 800, 600), view=(400, 300))
    assert small.shape == (300, 400, 3)


def test_old_print_damage_is_repaired_and_the_switch_brings_it_back(fakes, tmp_path):
    _folder, pe, _pm = fakes
    import cv2
    img = _soft(400, 300)
    img = np.clip(img.astype(int) // 2 + 90, 0, 255).astype(np.uint8)
    for x in range(40, 380, 30):                                   # black scratches: > 2 % of the photo
        cv2.line(img, (x, 10), (x + 20, 290), (0, 0, 0), 3)
    src = _save(img, tmp_path / "old.png")
    meta = pe.job(src, str(tmp_path / "c"))
    assert meta["old"] and meta["repaired"] and meta["damage_share"] > 0.02
    st = pe.Stages(str(tmp_path / "c"))
    mask = np.load(tmp_path / "c" / "m.npy") > 0
    fixed = st.render({"strength": 0, "colour": False}, 1)
    damaged = st.render({"strength": 0, "colour": False, "repair": False}, 1)
    assert fixed[mask].mean() > damaged[mask].mean() + 40              # the scratches were filled
    near = cv2.dilate(mask.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0    # (the fill's soft edge)
    assert np.array_equal(fixed[~near], damaged[~near])                # nothing else touched


def test_brushed_marks_are_repaired(fakes, tmp_path):
    _folder, pe, _pm = fakes
    import cv2
    src = _save(_textured(300, 200), tmp_path / "p.png")
    marks = np.zeros((200, 300), np.uint8)
    marks[50:90, 60:120] = 255
    mp = tmp_path / "marks.png"
    cv2.imencode(".png", marks)[1].tofile(str(mp))
    meta = pe.job(src, str(tmp_path / "c"), marks=str(mp))
    assert meta["repaired"] and meta["user_marks"]
    st = pe.Stages(str(tmp_path / "c"))
    out = st.render({"strength": 0, "colour": False}, 1)
    assert np.abs(out[60:80, 70:110].astype(int) - 128).max() <= 2      # (the fake filler paints mid-grey)


def _face_job(pe, monkeypatch, tmp_path, eyes=120, frontal=True, name="f"):
    """One face, given to the engine (the fake face finder finds none)."""
    import cv2
    img = _soft(600, 500, 5)
    cx, cy = 300, 230
    cv2.ellipse(img, (cx, cy + 20), (int(eyes * 1.1), int(eyes * 1.4)), 0, 0, 360, (190, 150, 130), -1)
    le, re = (cx - eyes / 2, cy), (cx + eyes / 2, cy)
    nose = (cx, cy + eyes * 0.45) if frontal else (re[0] + eyes * 0.1, cy + eyes * 0.45)
    lm = np.array([le, re, nose, (cx - eyes * 0.4, cy + eyes * 0.9), (cx + eyes * 0.4, cy + eyes * 0.9)], np.float64)
    box = np.array([cx - eyes * 1.2, cy - eyes * 1.3, cx + eyes * 1.2, cy + eyes * 1.6])
    monkeypatch.setattr(pe, "find_faces", lambda _m, _i: [{"box": box, "lm": lm, "score": 0.99}])
    src = _save(img, tmp_path / f"{name}.png")
    meta = pe.job(src, str(tmp_path / name))
    return meta, pe.Stages(str(tmp_path / name)), box


def test_a_face_is_pasted_back_only_inside_its_soft_mask(fakes, tmp_path, monkeypatch):
    _folder, pe, _pm = fakes
    meta, st, box = _face_job(pe, monkeypatch, tmp_path)
    face = meta["faces"][0]
    assert "M" in face and face["gain"] > 1.15, face
    with_face = st.render({"strength": 1.0, "detail": False}, 1)
    without = st.render({"strength": 1.0, "detail": False, "faces": False}, 1)
    diff = np.abs(with_face.astype(int) - without.astype(int)).sum(2)
    x0, y0, x1, y1 = (int(v) for v in box)
    assert diff[y0:y1, x0:x1].mean() > 1                         # the face changed
    outside = np.ones_like(diff, bool)
    outside[max(0, y0 - 60):y1 + 60, max(0, x0 - 60):x1 + 60] = False
    assert diff[outside].max() == 0                               # nothing outside it
    assert "1 face rebuilt" in st.describe()


def test_a_side_view_and_a_tiny_face_are_skipped(fakes, tmp_path, monkeypatch):
    _folder, pe, _pm = fakes
    meta, st, _b = _face_job(pe, monkeypatch, tmp_path, frontal=False, name="side")
    assert meta["faces"][0]["skip"] == "side view" and not st.can("faces")
    meta, st, _b = _face_job(pe, monkeypatch, tmp_path, eyes=10, name="tiny")
    assert meta["faces"][0]["skip"] == "too small"


def test_exif_turn_8_comes_out_upright_and_save_never_overwrites(fakes, tmp_path):
    _folder, pe, _pm = fakes
    from PIL import Image
    img = _textured(300, 200)
    exif = Image.Exif()
    exif[0x0112] = 8
    exif[0x0132] = "2001:02:03 04:05:06"
    exif[0x0110] = "Test camera"
    src = _save(img, tmp_path / "turned.jpg", exif=exif.tobytes(), quality=95)
    up, _src = pe.load_upright(src)
    assert up.shape == (300, 200, 3)                              # turn 8: stands upright
    out = pe.output_path(src)
    assert out.endswith("turned enhanced.jpg") and out != src
    with pytest.raises(pe.EnhanceError):
        pe.save(up, src, src)
    pe.save(up, src, out)
    again = pe.output_path(src)
    assert again.endswith("turned enhanced (2).jpg")              # never an existing file either
    saved = Image.open(out)
    ex = saved.getexif()
    assert ex.get(0x0112) == 1 and ex.get(0x0132) == "2001:02:03 04:05:06" and ex.get(0x0110) == "Test camera"
    assert saved.size == (200, 300)
    png = _save(img, tmp_path / "p.png")
    assert pe.output_path(png).endswith("p enhanced.png")          # PNG stays PNG


def test_old_stages_are_cleared_but_the_last_few_stay(fakes, tmp_path):
    _folder, pe, _pm = fakes
    root = tmp_path / "rp"
    for i in range(7):
        d = root / f"c{i}"
        d.mkdir(parents=True)
        os.utime(d, (1000 + i, 1000 + i))
    assert pe.prune_caches(keep=4, root=str(root), spare=str(root / "c0")) == 2
    assert sorted(p.name for p in root.iterdir()) == ["c0", "c3", "c4", "c5", "c6"]


def test_a_model_with_a_wrong_sha256_is_refused(fakes):
    folder, _pe, pm = fakes
    pm.checked("retinaface-mv2.onnx")                             # the right file passes
    p = folder / "gfpgan-v1.4.onnx"
    data = bytearray(p.read_bytes())
    data[-1] ^= 0xFF                                              # same size, different content
    p.write_bytes(bytes(data))
    with pytest.raises(pm.ModelError):
        pm.checked("gfpgan-v1.4.onnx")


def test_get_stays_unavailable_until_the_models_are_published(fakes, monkeypatch):
    _folder, _pe, pm = fakes
    from udp import engines
    assert not pm.PUBLISHED
    with pytest.raises(pm.ModelError):
        pm.download()
    es = engines.status("photo")
    assert es.present and es.version == pm.VERSION
    monkeypatch.setenv("RANGVO_PHOTO_MODELS", "/nowhere")
    monkeypatch.setattr(pm, "dev_folder", lambda: Path("/nowhere"))
    assert "not published" in engines.status("photo").note


# ------------------------------------------------------------------ the helper process
def test_the_ai_runs_in_the_helper_and_stop_ends_it(fakes, tmp_path):
    _folder, pe, _pm = fakes
    src = _save(_soft(500, 400), tmp_path / "soft.png")
    seen = []
    meta = pe.enhance(src, str(tmp_path / "c"), progress=lambda f, label="": seen.append((f, label)))
    assert meta["detail"] == "x4plus" and (tmp_path / "c" / "meta.json").exists()
    assert seen and seen[-1][0] == 1.0 and any(lbl.startswith("Adding detail") for _f, lbl in seen)
    big = _save(_soft(1800, 1400), tmp_path / "big.png")
    stop = threading.Event()

    def progress(f, label=""):
        if label.startswith("Adding detail"):
            stop.set()
    t = time.time()
    with pytest.raises(InterruptedError):
        pe.enhance(big, str(tmp_path / "d"), progress=progress, stop=stop, threads=1, tiles=(64,))
    assert time.time() - t < 60 and not (tmp_path / "d" / "meta.json").exists()


def test_a_memory_error_is_retried_with_smaller_tiles(fakes, tmp_path, monkeypatch):
    _folder, pe, _pm = fakes
    from udp import pdf_jobs
    from udp.pdf_tools import PdfError
    tiles = []

    def fake_run(job, progress=None, stop=None, **kw):
        tiles.append(kw["tile"])
        if kw["tile"] > 64:
            raise PdfError("The PDF helper stopped unexpectedly: bad allocation")
        return {"ok": True}
    monkeypatch.setattr(pdf_jobs, "run", fake_run)
    assert pe.enhance("x.jpg", str(tmp_path)) == {"ok": True}
    assert tiles == [256, 128, 64]
    monkeypatch.setattr(pdf_jobs, "run", lambda *a, **k: (_ for _ in ()).throw(PdfError("Can't find x.jpg")))
    with pytest.raises(pe.EnhanceError, match="Can't find"):
        pe.enhance("x.jpg", str(tmp_path))


# ------------------------------------------------------------------ the screen
@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def test_images_has_convert_and_enhance_and_fits_1366x768(app, settings, fakes):
    from udp.gui.images_page import ImagesPage
    page = ImagesPage(settings)
    page.resize(1366 - 230, 768 - 120)
    page.show()
    assert page.stack.currentWidget() is page.convert_w and page.enhance_w is None   # nothing loaded until asked
    page.mode_bar.setCurrentIndex(1)
    assert page.stack.currentWidget() is page.enhance_w
    en = page.enhance_w
    assert en.minimumSizeHint().width() <= 1366 - 230 and en.minimumSizeHint().height() <= 768 - 200
    en.adjust_b.setChecked(True)
    app.processEvents()
    assert en.adjust.isVisible() and en.adjust.geometry().right() <= page.width()
    page.mode_bar.setCurrentIndex(0)
    assert page.stack.currentWidget() is page.convert_w and page.list is not None   # Convert is as it was
    page.close()


def test_open_enhance_compare_and_save(app, settings, fakes, tmp_path, monkeypatch):
    _folder, pe, _pm = fakes
    from udp.gui import photo_enhance_page as pep
    from udp.gui.images_page import ImagesPage
    page = ImagesPage(settings)
    page.resize(1100, 650)
    page.show()
    src = _save(_soft(500, 400), tmp_path / "photo.png")
    page.show_enhance(src)
    en = page.enhance_w
    assert wait(app, lambda: en.view.original is not None)
    assert en._can_enhance() and en.stages is None and "Press Enhance" in en.line.text()
    pos = {b: b.mapTo(en, b.rect().topLeft()) for b in (en.enhance_b, en.stop_b, en.save_b)}
    en.enhance_b.click()
    assert wait(app, lambda: en.stages is not None, 60), en.line.text()
    for b, p in pos.items():
        assert b.mapTo(en, b.rect().topLeft()) == p                  # buttons never move
    assert en.scale_btns[4].isChecked() and en.view.scale == 4
    assert wait(app, lambda: en.view._pix is not None and en.view._pix[2] is not None)
    # Strength: re-mixed on a thread, the UI thread only hands it over
    t = time.perf_counter()
    en.strength.setValue(30)
    assert time.perf_counter() - t < 0.15
    assert en.view.settings["strength"] == 0.3
    en.scale_btns[2].click()
    assert en.view.scale == 2
    en.sw["detail"].setChecked(False)
    assert not en.view.settings["detail"]
    assert not en.sw["repair"].isEnabled() or not en.stages.can("repair")
    out = tmp_path / "chosen.jpg"
    monkeypatch.setattr(pep.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    en.save()
    assert wait(app, lambda: out.exists() and not en._saving, 30), en.line.text()
    from PIL import Image
    assert Image.open(out).size == (1000, 800)
    monkeypatch.setattr(pep.QFileDialog, "getSaveFileName", lambda *a, **k: (src, ""))
    before = os.path.getmtime(src)
    en.save()
    assert "never overwritten" in en.line.text() and os.path.getmtime(src) == before
    # a photo opened again shows its result at once (the stages are kept per photo version)
    en.open_path(src)
    assert wait(app, lambda: en.stages is not None)
    page.close()


def test_stop_while_enhancing(app, settings, fakes, tmp_path):
    from udp.gui.photo_enhance_page import PhotoEnhancePage
    en = PhotoEnhancePage(settings)
    en.resize(1000, 600)
    en.show()
    src = _save(_soft(1800, 1400), tmp_path / "big.png")
    en.open_path(src)
    assert wait(app, lambda: en.view.original is not None)
    en.enhance()
    assert en._running and en.stop_b.isEnabled() and not en.open_b.isEnabled()
    assert wait(app, lambda: en.prog.value() > 0 or not en._running, 30)
    en.stop()
    assert wait(app, lambda: not en._running, 30)
    assert en.stages is None and not en.stop_b.isEnabled() and en.open_b.isEnabled()
    en.close()


def test_the_brush_marks_and_repair_again(app, settings, fakes, tmp_path):
    from PySide6.QtCore import QPointF
    from udp.gui.photo_enhance_page import PhotoEnhancePage
    en = PhotoEnhancePage(settings)
    en.resize(1000, 600)
    en.show()
    src = _save(_textured(400, 300), tmp_path / "p.png")
    en.open_path(src)
    assert wait(app, lambda: en.view.original is not None)
    en.enhance()
    assert wait(app, lambda: en.stages is not None, 60)
    assert not en._marks_dirty and en.view.marks is not None and not en.view.marks.any()
    en.adjust_b.setChecked(True)
    en.mark_b.setChecked(True)
    assert en.view.brush == "mark"
    v = en.view
    v._drag = "mark"
    v._paint_at(v.to_screen(QPointF(200, 150)))
    v.mouseReleaseEvent(None)
    assert v.marks.any() and en._marks_dirty
    first = str(en.stages.folder)
    en.repair_again()
    assert wait(app, lambda: not en._running and en.stages is not None and en.stages.can("repair"), 60), en.line.text()
    # a new run never writes over the stages on screen (Windows keeps them open – "Can't write b0.npy")
    assert str(en.stages.folder) != first and os.path.dirname(first) == os.path.dirname(str(en.stages.folder))
    en.close()


def test_open_file_in_app_goes_straight_to_enhance(app, settings, fakes, tmp_path, monkeypatch):
    from udp.gui import main_window
    calls = []

    class FakeImages:
        def show_enhance(self, p):
            calls.append(p)
    w = main_window.MainWindow.__new__(main_window.MainWindow)
    monkeypatch.setattr(main_window.MainWindow, "show_page", lambda self, k: None)
    monkeypatch.setattr(main_window.MainWindow, "current_page", lambda self: "images")
    monkeypatch.setattr(main_window.MainWindow, "page", lambda self, k: FakeImages())
    monkeypatch.setattr(main_window.MainWindow, "need_pack", lambda self, p: True)
    src = _save(_textured(100, 80), tmp_path / "x.jpg")
    main_window.MainWindow.open_file_in_app(w, src, "images:enhance")
    assert calls == [src]


def test_the_private_face_engine_never_goes_public(fakes):
    _folder, _pe, pm = fakes
    root = Path(__file__).resolve().parents[1]
    bat = (root / "build_exe.bat").read_text(encoding="utf-8", errors="replace")
    assert "--exclude-module udp.photo_private" in bat.split('if /i "%~1"=="personal"')[0]
    pub = root.parent / "publish" / "make_public_copy.py"
    if pub.exists():                                             # (the GitHub copy has no publish folder)
        assert "udp/photo_private.py" in pub.read_text(encoding="utf-8")
    src = (root / "udp" / "photo_models.py").read_text(encoding="utf-8")
    assert "except ImportError:" in src and "photo_private" in src   # the public app works without it
