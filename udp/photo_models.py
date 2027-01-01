"""Phase 113 – the photo enhancer's model files (the "photo" engine in Features & engines). No widgets.

Six ONNX / NumPy files, made by `scripts/export_photo_models.py` from the authors' official weights and checked
against them (largest difference 0.000007):

| file | what | licence |
|---|---|---|
| realesr-general-x4v3.onnx + realesr-general-blend.npz | detail & noise, fast (weak-denoise twin) | BSD-3 |
| realesrgan-x4plus.onnx | detail & size for small / old photos | BSD-3 |
| gfpgan-v1.4.onnx | faces | Apache-2.0 |
| retinaface-mv2.onnx | face finder (5 points) | MIT |
| scratch-detector.onnx | damage finder for old prints (Microsoft, "Bringing Old Photos Back to Life") | MIT |

Where they are looked for, in this order: `RANGVO_PHOTO_MODELS` (a folder), the app's own store
(`<data>/models/photo`), and – while Rangvo is developed – `models\\photo` next to `desktop_app`. The first folder
that holds a file wins (file by file). LaMa (the damage filler) is the "fill" engine of Phase 104 (`scan_fill`), or
`models\\inpainting_lama_2025jan.onnx` next to `desktop_app`.

Every file is checked against its SHA-256 the first time it is used (a wrong or damaged file is refused); the check is
remembered by size and time in `<data>/models/photo-checked.json`, so it costs nothing afterwards.

Private engines (the owner's rule, 9 Dec 2026): a model whose licence doesn't fit Rangvo's (AGPL-3.0, used freely)
may live in `udp/photo_private.py` – kept out of the public copy and the public build. `private()` returns what it
offers; the public app simply has none. See PRIVATE_ENGINES.md (never published).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from . import paths

# name → (bytes, sha256). Base set (needed for every photo) and the old-photo set (downloaded when first needed).
FILES: dict[str, tuple[int, str]] = {
    "realesr-general-x4v3.onnx": (4866396, "0ffa1fb93ebfedda383e31ff9013d40b1abdfa86cb0e8276e6fec190cae39120"),
    "realesr-general-blend.npz": (9760548, "a86309f80c1add60bf722112af8e50986e815a5e939b226512a590f4490f3c59"),
    "realesrgan-x4plus.onnx": (67051618, "d5581028c02bc2a1a0a47da614206d05c34945fbd103a9bd846a7011304e8024"),
    "gfpgan-v1.4.onnx": (340351416, "b7825343505006196b11b9cd019a6995fc7ecc5a3ff758bca52184d85a524042"),
    "retinaface-mv2.onnx": (12506811, "3ca44c045651cabeed1193a1fae8946ad1f3a55da8fa74b341feab5a8319f757"),
    "scratch-detector.onnx": (150609685, "cf6da532e3eb92436db73049539d39c7902b64a6c7b5bfe7c91c5793fad71f8f"),
}
if os.environ.get("UDP_PHOTO_MANIFEST"):       # (tests: tiny fake models with their own sizes / SHA-256 – like UDP_DATA_DIR)
    FILES = {k: (v["bytes"], v["sha256"])
             for k, v in json.loads(Path(os.environ["UDP_PHOTO_MANIFEST"]).read_text(encoding="utf-8")).items()}
BASE = ("realesr-general-x4v3.onnx", "realesr-general-blend.npz", "realesrgan-x4plus.onnx", "gfpgan-v1.4.onnx",
        "retinaface-mv2.onnx")
OLD = ("scratch-detector.onnx",)
LAMA = "inpainting_lama_2025jan.onnx"
VERSION = "models-photo-1"
# The GitHub pre-release the app downloads from. Not published yet (the owner's decision, 9 Dec 23:09: develop to a
# milestone first) – until then Get stays unavailable and the files come from models\photo.
RELEASE_URL = "https://github.com/rangvo/rangvo/releases/download/models-photo-1/"
PUBLISHED = False
MB_BASE = 435
MB_OLD = 151

_lock = threading.Lock()


class ModelError(Exception):
    pass


# ------------------------------------------------------------------ where
def store() -> Path:
    return paths.data_dir() / "models" / "photo"


def dev_folder() -> Path:
    from .tools import app_root
    return app_root().parent / "models" / "photo"


def folders() -> list[Path]:
    out = []
    env = os.environ.get("RANGVO_PHOTO_MODELS")
    if env:
        out.append(Path(env))
    out.append(store())
    out.append(dev_folder())
    return out


def find(name: str, size: int | None = None) -> Path | None:
    """The first copy of `name` with the right size (the SHA-256 is checked by `checked`)."""
    size = size if size is not None else FILES[name][0] if name in FILES else None
    for d in folders():
        p = d / name
        try:
            if p.is_file() and (size is None or p.stat().st_size == size):
                return p
        except OSError:
            continue
    return None


def lama_path() -> Path | None:
    from . import scan_fill
    if scan_fill.have_model():
        return Path(scan_fill.model_path())
    from .tools import app_root
    places = [app_root().parent / "models" / LAMA]
    if os.environ.get("RANGVO_PHOTO_MODELS"):
        places.insert(0, Path(os.environ["RANGVO_PHOTO_MODELS"]).parent / LAMA)
    for p in places:
        if p.is_file() and p.stat().st_size == scan_fill.SIZE:
            return p
    return None


# ------------------------------------------------------------------ checking (once per file version)
def _checked_file() -> Path:
    return paths.data_dir() / "models" / "photo-checked.json"


def _read_checked() -> dict:
    try:
        return json.loads(_checked_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def sha256_of(path: Path, stop: threading.Event | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            if stop is not None and stop.is_set():
                raise InterruptedError("Stopped")
            h.update(chunk)
    return h.hexdigest()


def checked(name: str, stop: threading.Event | None = None, expect: tuple[int, str] | None = None) -> Path:
    """The file's path once it is known to be the right file; ModelError when it is missing or wrong. `expect`
    (bytes, sha256) for a file that isn't in FILES (a private engine's)."""
    size, sha = expect or FILES[name]
    p = find(name, size)
    if p is None:
        raise ModelError(f"The photo enhancer's model {name} is missing")
    st = p.stat()
    key = str(p)
    stamp = [st.st_size, st.st_mtime_ns]
    with _lock:
        known = _read_checked()
        if known.get(key) == stamp:
            return p
    if sha256_of(p, stop) != sha:
        raise ModelError(f"{name} isn't the expected file (its SHA-256 differs) – it was not used")
    with _lock:
        known = _read_checked()
        known[key] = stamp
        try:
            _checked_file().parent.mkdir(parents=True, exist_ok=True)
            _checked_file().write_text(json.dumps(known), encoding="utf-8")
        except OSError:
            pass
    return p


# ------------------------------------------------------------------ what is there
def have_runtime() -> bool:
    import importlib.util
    return all(importlib.util.find_spec(m) is not None for m in ("onnxruntime", "cv2", "numpy"))


def have_base() -> bool:
    return all(find(n) is not None for n in BASE)


def have_old() -> bool:
    return all(find(n) is not None for n in OLD) and lama_path() is not None


def ready() -> bool:
    return have_runtime() and have_base()


def missing() -> list[str]:
    return [n for n in BASE + OLD if find(n) is None]


def size_on_disk() -> int:
    total = 0
    for n in FILES:
        p = store() / n
        if p.is_file():
            total += p.stat().st_size
    return total


def where() -> str:
    p = find(BASE[0])
    return str(p.parent) if p is not None else str(store())


def private() -> dict:
    """Engines only in the owner's own copy (udp/photo_private.py – never published). {} in the public app."""
    try:
        from . import photo_private  # type: ignore[attr-defined]
    except ImportError:
        return {}
    try:
        return dict(photo_private.engines())
    except Exception:  # noqa: BLE001  (a private add-on must never stop the enhancer)
        return {}


# ------------------------------------------------------------------ getting and removing
def download(names=BASE, progress=None, stop: threading.Event | None = None) -> None:
    """The files from the models-photo-1 release, each checked against its SHA-256 (a wrong file is never kept)."""
    if not PUBLISHED:
        raise ModelError("The photo models aren't published for download yet – put the files in models\\photo")
    import urllib.request
    d = store()
    d.mkdir(parents=True, exist_ok=True)
    want = [n for n in names if find(n) is None]
    total = sum(FILES[n][0] for n in want) or 1
    done = 0
    for n in want:
        sha = FILES[n][1]
        dest = d / n
        tmp = d / (n + ".part")
        h = hashlib.sha256()
        try:
            req = urllib.request.Request(RELEASE_URL + n, headers={"User-Agent": "Rangvo"})
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:   # noqa: S310 (fixed address)
                while True:
                    if stop is not None and stop.is_set():
                        raise InterruptedError("Stopped")
                    chunk = r.read(512 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    if progress:
                        progress(min(0.999, done / total))
            if h.hexdigest() != sha:
                raise ModelError(f"{n} isn't the expected file (its SHA-256 differs) – nothing was kept")
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                tmp.unlink()
    if progress:
        progress(1.0)


def remove() -> int:
    """Only the app's own store is emptied (a developer's models\\photo folder is never touched)."""
    freed = 0
    d = store()
    for n in FILES:
        p = d / n
        if p.is_file():
            freed += p.stat().st_size
            p.unlink()
    return freed
