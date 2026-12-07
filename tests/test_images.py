"""Phase 13: image converter & editor."""
import io
import os

import pytest
from PIL import Image

from udp.images import (INPUT_EXTS, OUTPUTS, ImageBatch, ImageOptions, apply_edits, convert_file,
                        open_image, preview, run_batch)


@pytest.fixture()
def photo(tmp_path):
    p = tmp_path / "in" / "photo.jpg"
    p.parent.mkdir()
    im = Image.new("RGB", (1200, 800), (20, 120, 220))
    for x in range(0, 1200, 100):
        im.paste((230, 60, 40), (x, 0, x + 50, 800))
    ex = Image.Exif()
    ex[0x010F] = "TestCam"      # Make
    ex[0x0112] = 6              # rotated 90° by the camera
    im.save(p, "JPEG", quality=95, exif=ex.tobytes(), dpi=(300, 300))
    return str(p)


@pytest.mark.parametrize("fmt", list(OUTPUTS))
def test_every_output_format(photo, tmp_path, fmt):
    out = convert_file(photo, ImageOptions(fmt=fmt, output_dir=str(tmp_path / "out")))
    assert len(out) == 1 and out[0].endswith(OUTPUTS[fmt][1]) and os.path.getsize(out[0]) > 0
    if fmt != "pdf":
        with open_image(out[0]) as im:
            assert max(im.size) >= 16


def test_exif_rotation_metadata_dpi(photo, tmp_path):
    out = convert_file(photo, ImageOptions(fmt="jpg", output_dir=str(tmp_path)))[0]
    im = Image.open(out)
    assert im.size == (800, 1200)                          # camera rotation applied
    assert im.getexif().get(0x010F) == "TestCam" and im.getexif().get(0x0112) == 1
    assert round(im.info["dpi"][0]) == 300
    out2 = convert_file(photo, ImageOptions(fmt="jpg", keep_metadata=False, dpi=72, output_dir=str(tmp_path)))[0]
    im2 = Image.open(out2)
    assert not im2.getexif().get(0x010F) and round(im2.info["dpi"][0]) == 72


def test_edits(photo):
    src = Image.open(photo)
    im = apply_edits(src, ImageOptions(crop_aspect="1:1", rotate=90, resize_mode="fit", width=300))
    assert im.size == (300, 300)
    im = apply_edits(src, ImageOptions(resize_mode="percent", percent=50, flip_h=True))
    assert im.size == (400, 600)
    g = apply_edits(src, ImageOptions(grayscale=True)).convert("RGB")
    r, gg, b = g.getpixel((10, 10))
    assert r == gg == b
    s = apply_edits(src, ImageOptions(sepia=True)).convert("RGB").getpixel((10, 10))
    assert s[0] > s[2]                                     # warm tone
    wm = apply_edits(src, ImageOptions(wm_text="© Tanmoy", wm_pos="bottom-right", wm_opacity=1.0,
                                       wm_color="#00ff00", wm_size=80))
    w, h = wm.size
    greens = sum(1 for x in range(w - 400, w) for y in range(h - 150, h, 3)
                 if wm.getpixel((x, y))[1] > 200 and wm.getpixel((x, y))[0] < 80)
    assert greens > 50


def test_image_watermark_tile_and_transparency(tmp_path):
    logo = tmp_path / "logo.png"
    Image.new("RGBA", (100, 50), (255, 0, 0, 255)).save(logo)
    src = tmp_path / "t.png"
    Image.new("RGBA", (400, 400), (0, 0, 255, 0)).save(src)           # fully transparent
    out = convert_file(str(src), ImageOptions(fmt="jpg", background="#ffff00", wm_image=str(logo),
                                              wm_pos="top-left", wm_scale=0.25, wm_opacity=1.0,
                                              output_dir=str(tmp_path)))[0]
    im = Image.open(out).convert("RGB")
    assert im.getpixel((300, 300))[0] > 200 and im.getpixel((300, 300))[2] < 80    # yellow background
    assert im.getpixel((20, 15))[0] > 200 and im.getpixel((20, 15))[1] < 80        # red logo


def test_animated_gif_stays_animated(tmp_path):
    frames = [Image.new("RGB", (60, 40), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    src = tmp_path / "anim.gif"
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=120, loop=0)
    out = convert_file(str(src), ImageOptions(fmt="webp", output_dir=str(tmp_path)))[0]
    assert Image.open(out).n_frames == 3


def test_heic_avif_raw_psd_pdf_inputs(tmp_path):
    base = Image.new("RGB", (320, 200), (10, 200, 90))
    heic = tmp_path / "a.heic"
    base.save(heic, "HEIF")
    avif = tmp_path / "b.avif"
    base.save(avif, "AVIF")
    import pymupdf
    pdf = tmp_path / "doc.pdf"
    d = pymupdf.open()
    for _ in range(2):
        d.new_page(width=300, height=200).insert_text((50, 100), "hello")
    d.save(pdf)
    for f in (heic, avif):
        assert convert_file(str(f), ImageOptions(fmt="png", output_dir=str(tmp_path / "o")))
    outs = convert_file(str(pdf), ImageOptions(fmt="png", output_dir=str(tmp_path / "o")))
    assert len(outs) == 2 and outs[1].endswith("doc-page2.png")
    assert {".heic", ".avif", ".cr2", ".nef", ".dng", ".psd", ".pdf", ".tiff"} <= INPUT_EXTS
    assert len(INPUT_EXTS) >= 45


def test_batch_parallel_pdf_combine_and_preview(photo, tmp_path):
    files = []
    for i in range(6):
        p = tmp_path / f"p{i}.png"
        Image.new("RGB", (200 + i, 100), (i * 30, 50, 50)).save(p)
        files.append(str(p))
    seen = []
    b = run_batch(ImageBatch(files + [str(tmp_path / "missing.png")],
                             ImageOptions(fmt="webp", output_dir=str(tmp_path / "b"))),
                  on_progress=lambda bb: seen.append(bb.done))
    assert b.done == 7 and len(b.outputs) == 6 and len(b.failed) == 1 and max(seen) == 7
    pdf = run_batch(ImageBatch(files, ImageOptions(fmt="pdf", pdf_single_file=True, output_dir=str(tmp_path / "c"))))
    import pymupdf
    assert pymupdf.open(pdf.outputs[0]).page_count == 6
    png = preview(photo, ImageOptions(grayscale=True, crop_aspect="1:1"))
    im = Image.open(io.BytesIO(png))
    assert im.size[0] == im.size[1]
