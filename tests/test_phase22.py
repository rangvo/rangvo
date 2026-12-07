"""Phase 22 – size, speed and stability."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_main_window_starts_without_loading_pymupdf_or_pillow(tmp_path):
    code = ("import os, sys; os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
            "from PySide6.QtWidgets import QApplication; app = QApplication([])\n"
            "import udp.gui.main_window\n"
            "print(sorted(m for m in ('pymupdf', 'fitz', 'PIL', 'pillow_heif', 'cv2', 'onnxruntime', 'yt_dlp', "
            "'libtorrent', 'pdf2docx') if m in sys.modules))")
    env = dict(os.environ, UDP_DATA_DIR=str(tmp_path), PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=ROOT,
                         timeout=120)
    assert out.returncode == 0, out.stderr[-1500:]
    assert out.stdout.strip().splitlines()[-1] == "[]"      # (each loads when its page or task is first used)


def test_file_type_lists_are_the_same_everywhere():
    from udp import formats, images, library, reader_core
    assert reader_core.BOOK_EXTS is formats.BOOK_EXTS and library.BOOK_EXTS is formats.BOOK_EXTS
    assert images.INPUT_EXTS is formats.IMAGE_INPUT_EXTS and images.RAW_EXTS <= images.INPUT_EXTS
    assert ".heic" in images.INPUT_EXTS and ".epub" in reader_core.BOOK_EXTS and ".cr3" in formats.RAW_EXTS


def test_one_opencv_and_an_optimized_build():
    hw = (ROOT / "requirements-handwriting.txt").read_text()
    lines = [ln.split("#")[0].strip() for ln in hw.splitlines()]
    assert not any(ln.startswith(("rapidocr", "opencv-python")) for ln in lines)   # rapidocr: --no-deps
    assert "opencv-python-headless" in (ROOT / "requirements.txt").read_text()
    setup = (ROOT / "setup.bat").read_text()
    assert '--no-deps "rapidocr' in setup and "pip uninstall -y opencv-python" in setup
    build = (ROOT / "build_exe.bat").read_text()
    assert "--optimize 1" in build and '--no-deps "rapidocr' in build
    for mod in ("tkinter", "matplotlib", "pandas", "scipy", "sklearn"):
        assert f"--exclude-module {mod}" in build
