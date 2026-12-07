"""AI handwriting reader: a small vision-language model run on this PC by llama.cpp.

Why: the line-shape OCR engines (Tesseract, PP-OCR) read letter shapes but don't know the language, so on
joined-up writing they produce "fimatide" for "bonafide". A vision-language model reads the way people do –
the shapes *and* the sentence – which is what handwriting needs.

How (free, offline, no setup):
* llama.cpp (MIT licence) – one ~33 MB download from its GitHub releases. The Windows build used here
  includes the CPU engine and a Vulkan engine, so any graphics card with a normal driver (NVIDIA, AMD,
  Intel) speeds it up automatically; without one it runs on the CPU.
* One model, chosen and downloaded once (1–4 GB, Apache-2.0) from Hugging Face; after that it works
  without internet.
* llama.cpp's `llama-server` runs as a child process, listening only on 127.0.0.1 (this PC); it is
  stopped when the reading ends, and Windows ends it with the app's helper process if that is stopped.
"""
from __future__ import annotations

import base64
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from . import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

RUNTIME_TAG = "b11344"            # tested llama.cpp release (pinned, so an update can't silently break reading)
_GH = "https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{name}"
RUNTIME_SHA256 = {                # checked after download (computed from the tested release files)
    f"llama-{RUNTIME_TAG}-bin-win-vulkan-x64.zip": "f561d5af233f802bd0605ff281fd204fba162dfaf09032a361e244ad292ba397",
    f"llama-{RUNTIME_TAG}-bin-ubuntu-x64.tar.gz": "5bf3a508d3a4cda3d12a1bdf56bd2ec38180a9ecba245189512b2ae7781a09fb",
}
_HF = "https://huggingface.co/{repo}/resolve/{rev}/{file}"
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class VlmError(RuntimeError):
    pass


@dataclass(frozen=True)
class Model:
    key: str
    name: str
    repo: str
    file: str
    mmproj: str
    size_gb: float                 # download size (model + vision part), for the screen
    note: str
    rev: str = "main"              # the tested version of the files (a commit of the repository)
    style: str = "chat"            # chat = instructions in plain words; paddle = the model's own "OCR:" task word
    mode: str = "page"             # how it reads best (measured): "page" at once or "lines" one by one
    args: tuple = ()               # extra llama-server settings this model needs
    licence: str = "Apache-2.0"


# llama.cpp warns that Qwen vision models need at least 1024 picture tokens to read accurately (by default a
# line picture gets far fewer)
QWEN_ARGS = ("--image-min-tokens", "1024")

# Measured on the app owner's PC (GTX 1050 Ti, 16 GB) with scripts/hw_model_test.py on his own cursive petition
# and Hindi / Bengali handwritten pages, whole page at once ("page"), 2 Oct 2026:
#   Qwen 3.5 4B   English 79 % words right / 7.8 % wrong characters, Hindi 56 % / 16.5 %, Bengali 46 % / 17.9 %,
#                 36–51 s a page
#   Qwen 3.5 2B   English: copied the offline engine's rough reading instead of reading; Hindi 56 % / 14.9 %,
#                 Bengali 46 % / 21.7 %, 17–22 s a page
#   PaddleOCR-VL  English 60 % / 18.1 %, Hindi 44 % / 31.9 %, Bengali 35 % / 27 %, 9–15 s a page
#   (the offline engine alone: English 27 % / 25.8 %). Line by line was slower and worse for every model.
MODELS: dict[str, Model] = {m.key: m for m in (
    Model("qwen3.5-4b", "Qwen 3.5 – 4B", "unsloth/Qwen3.5-4B-GGUF", "Qwen3.5-4B-Q4_K_M.gguf", "mmproj-F16.gguf",
          3.4, "best in the test (English cursive, Hindi, Bengali); ~40 s a page with a graphics card",
          "e87f176479d0855a907a41277aca2f8ee7a09523", args=QWEN_ARGS),
    Model("qwen3.5-2b", "Qwen 3.5 – 2B", "unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf", "mmproj-F16.gguf",
          1.9, "twice as fast, less reliable (failed on the English test page)",
          "f6d5376be1edb4d416d56da11e5397a961aca8ae", args=QWEN_ARGS),
    Model("paddleocr-vl-1.6", "PaddleOCR-VL 1.6", "PaddlePaddle/PaddleOCR-VL-1.6-GGUF", "PaddleOCR-VL-1.6-GGUF.gguf",
          "PaddleOCR-VL-1.6-GGUF-mmproj.gguf", 1.0, "smallest and fastest, clearly less accurate",
          "511b09642bb324401f15f97cc23bc67e8f0a291d", "paddle"),
)}
DEFAULT_MODEL = "qwen3.5-4b"

# ====================================================================== where things live
def ai_dir():
    """Windows: %LOCALAPPDATA%\\<app>\\ai – not the roaming app-data folder, so gigabytes of models are never
    copied around with a roaming Windows profile. (Tests / portable mode: inside UDP_DATA_DIR.)"""
    from pathlib import Path

    from . import APP_ID, paths
    old = paths.data_dir() / "ai"
    if sys.platform == "win32" and not os.environ.get("UDP_DATA_DIR") and os.environ.get("LOCALAPPDATA"):
        d = Path(os.environ["LOCALAPPDATA"]) / APP_ID / "ai"
        if old.is_dir() and not d.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(old, d)                   # (an earlier version kept them in the roaming folder)
            except OSError:                         # (in use, or another drive: keep using them where they are)
                return old
    else:
        d = old
    d.mkdir(parents=True, exist_ok=True)
    return d


def runtime_dir():
    return ai_dir() / f"llama.cpp-{RUNTIME_TAG}"


def model_dir(key: str):
    return ai_dir() / "models" / key


def _runtime_asset() -> str:
    if sys.platform == "win32":
        return f"llama-{RUNTIME_TAG}-bin-win-vulkan-x64.zip"
    if sys.platform.startswith("linux"):
        return f"llama-{RUNTIME_TAG}-bin-ubuntu-x64.tar.gz"
    raise VlmError("The AI reader is available on Windows (and Linux) only.")


def server_exe() -> str | None:
    """llama-server inside the downloaded runtime – or one given in UDP_LLAMA_SERVER (for developers)."""
    env = os.environ.get("UDP_LLAMA_SERVER")
    if env and os.path.isfile(env):
        return env
    root = runtime_dir()
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    if root.is_dir():
        for dirpath, _dirs, files in os.walk(root):
            if name in files:
                return os.path.join(dirpath, name)
    return None


_devices: list | None = None


def list_devices() -> list[str]:
    """Graphics cards llama.cpp can use (through Vulkan, i.e. the normal graphics driver), e.g.
    ["NVIDIA GeForce GTX 1050 Ti (4096 MiB, 3500 MiB free)"]. Empty: it will run on the CPU."""
    global _devices
    if _devices is None:
        exe = server_exe()
        if not exe:
            return []
        try:
            r = subprocess.run([exe, "--list-devices"], capture_output=True, text=True, timeout=60,
                               creationflags=NO_WINDOW, cwd=os.path.dirname(exe), errors="replace")
            text = (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.SubprocessError):
            return []
        part = text.split("Available devices:", 1)[-1] if "Available devices:" in text else ""
        _devices = [m.group(1).strip() for m in re.finditer(r"^\s*\w+\d+:\s*(.+)$", part, re.M)]
    return _devices


def runtime_ready() -> bool:
    return server_exe() is not None


def model_files(key: str) -> tuple[str, str]:
    m = MODELS[key]
    d = model_dir(key)
    return str(d / m.file), str(d / m.mmproj)


def model_ready(key: str) -> bool:
    if key not in MODELS:
        return False
    return all(os.path.isfile(p) and os.path.getsize(p) > 1_000_000 for p in model_files(key))


def installed_models() -> list[str]:
    return [k for k in MODELS if model_ready(k)]


def ready(key: str) -> bool:
    return runtime_ready() and model_ready(key)


def disk_used(key: str) -> int:
    d = model_dir(key)
    return sum(f.stat().st_size for f in d.glob("*") if f.is_file()) if d.is_dir() else 0


def remove_model(key: str) -> None:
    try:
        shutil.rmtree(model_dir(key))
    except FileNotFoundError:
        pass
    except OSError as e:
        raise VlmError("Couldn't delete the model – it is probably being used for a reading right now. Try again "
                       f"when the reading has finished. ({e.strerror or e})") from None


# ====================================================================== downloads
_busy: set[str] = set()
_busy_lock = threading.Lock()


def _expected(url: str) -> tuple[str, int]:
    """Hugging Face states each big file's SHA-256 and size (X-Linked-Etag / X-Linked-Size) before redirecting
    to its download server – used to check the finished file. ("", 0) when not given."""
    import httpx
    try:
        with httpx.Client(timeout=30, **_net(url)) as c:
            r = c.head(url, follow_redirects=False, headers={"User-Agent": _UA})
        tag = (r.headers.get("x-linked-etag") or "").strip('"W/ ')
        size = int(r.headers.get("x-linked-size") or 0)
        return (tag.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", tag) else ""), size
    except (httpx.HTTPError, ValueError):
        return "", 0


def _sha256(path: str, stop=None) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            if stop is not None and stop.is_set():
                raise InterruptedError("Stopped")
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: str, progress=None, stop=None, label: str = "", sha256: str = "") -> None:
    """Download with resume (a .part file is continued next time) and progress(done_bytes, total_bytes).
    One download per file at a time. With `sha256`, the finished file must match it (else it is deleted)."""
    with _busy_lock:
        if dest in _busy:
            raise VlmError(f"{label or os.path.basename(dest)} is already being downloaded – wait for it to finish.")
        _busy.add(dest)
    try:
        part = dest + ".part"
        _download_one(url, dest, progress, stop, label)
        # (checked before it gets its real name – a file that was never checked is never used)
        if sha256 and _sha256(part, stop) != sha256:
            os.remove(part)
            raise VlmError(f"The download of {label or os.path.basename(dest)} was damaged (its checksum doesn't "
                           "match) – it was deleted; please download it again.")
        os.replace(part, dest)
    finally:
        with _busy_lock:
            _busy.discard(dest)


def _net(url: str) -> dict:
    """httpx settings that behave like the rest of Windows: its certificate store (antivirus programs that check
    HTTPS add their own certificate there) and the system proxy (unless the address is excluded from it)."""
    import ssl
    import urllib.parse
    import urllib.request
    kw: dict = {"verify": ssl.create_default_context()}
    parts = urllib.parse.urlsplit(url)
    proxy = urllib.request.getproxies().get(parts.scheme)
    if proxy and not urllib.request.proxy_bypass(parts.hostname or ""):
        kw["proxy"] = proxy if "://" in proxy else "http://" + proxy
    return kw


def _download_one(url: str, dest: str, progress=None, stop=None, label: str = "") -> None:
    """Fill dest + '.part' (continuing what is there)."""
    import httpx
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    have = os.path.getsize(part) if os.path.exists(part) else 0
    headers = {"User-Agent": _UA}
    if have:
        headers["Range"] = f"bytes={have}-"
    try:
        with httpx.Client(follow_redirects=True, timeout=60, **_net(url)) as c, \
                c.stream("GET", url, headers=headers) as r:
            if r.status_code == 416:              # already complete
                return
            if r.status_code not in (200, 206):
                raise VlmError(f"Download failed ({r.status_code}) – {label or url}")
            if r.status_code == 200:
                have = 0                          # the server ignored the resume: start over
            total = have + int(r.headers.get("content-length") or 0)
            with open(part, "ab" if have else "wb") as f:
                done = have
                last = 0.0
                for chunk in r.iter_bytes(1 << 20):
                    if stop is not None and stop.is_set():
                        raise InterruptedError("Stopped")
                    f.write(chunk)
                    done += len(chunk)
                    if progress and time.monotonic() - last > 0.25:
                        last = time.monotonic()
                        progress(done, total)
        if total and os.path.getsize(part) < total:
            raise VlmError(f"The download of {label or os.path.basename(dest)} was cut off – try again "
                           "(it continues where it stopped).")
        if progress:
            progress(total or done, total or done)
    except httpx.HTTPError as e:
        raise VlmError(f"Couldn't download {label or os.path.basename(dest)}: {e} – check the internet "
                       "connection and try again (it continues where it stopped).") from e
    except InterruptedError:                      # (Stop – an OSError too, but not a disk problem)
        raise
    except OSError as e:                          # (disk full, folder not writable…)
        raise VlmError(f"Couldn't save {label or os.path.basename(dest)}: {e.strerror or e} – check that the drive "
                       f"has free space ({os.path.dirname(dest)}).") from e


def get_runtime(progress=None, stop=None) -> str:
    """Download and unpack llama.cpp once. Returns the llama-server path."""
    exe = server_exe()
    if exe:
        return exe
    name = _runtime_asset()
    root = runtime_dir()
    tmp = str(ai_dir() / name)
    url = _GH.format(tag=RUNTIME_TAG, name=name)
    _download(url, tmp, progress, stop, "the llama.cpp engine",
              RUNTIME_SHA256.get(name, "") if url.startswith("https://github.com/") else "")
    unpack = str(root) + ".unpack"
    shutil.rmtree(unpack, ignore_errors=True)
    os.makedirs(unpack)
    try:
        if name.endswith(".zip"):
            import zipfile
            with zipfile.ZipFile(tmp) as z:
                for info in z.infolist():
                    target = os.path.realpath(os.path.join(unpack, info.filename))
                    if not target.startswith(os.path.realpath(unpack) + os.sep):
                        raise VlmError("Unexpected file in the llama.cpp download")
                z.extractall(unpack)
        else:
            import tarfile
            with tarfile.open(tmp) as t:
                t.extractall(unpack, filter="data")
        shutil.rmtree(root, ignore_errors=True)
        for attempt in range(10):                 # (an antivirus may still be scanning the new files)
            try:
                os.replace(unpack, root)
                break
            except OSError:
                if attempt == 9:
                    raise VlmError("Couldn't finish setting up the llama.cpp engine – an antivirus may be checking "
                                   "it. Wait a minute and press Download again.") from None
                time.sleep(1)
    finally:
        shutil.rmtree(unpack, ignore_errors=True)
        try:
            os.remove(tmp)
        except OSError:
            pass
    exe = server_exe()
    if not exe:
        raise VlmError("llama-server wasn't found in the llama.cpp download")
    if sys.platform != "win32":
        os.chmod(exe, 0o755)
    return exe


def get_model(key: str, progress=None, stop=None) -> tuple[str, str]:
    """Download a model (and its vision part) once. progress(done, total) covers both files."""
    m = MODELS[key]
    gguf, proj = model_files(key)
    files = [(m.file, gguf), (m.mmproj, proj)]
    urls = {name: _HF.format(repo=m.repo, rev=m.rev, file=name) for name, _d in files}
    expect = {name: (_expected(urls[name]) if urls[name].startswith("https://huggingface.co/")
                     and not os.path.isfile(dest) else ("", 0)) for name, dest in files}
    need = 0
    for name, dest in files:
        if os.path.isfile(dest):
            continue
        size = expect[name][1] or int(m.size_gb * 1e9 * (0.2 if name == m.mmproj else 0.8))
        need += size - (os.path.getsize(dest + ".part") if os.path.isfile(dest + ".part") else 0)
    free = shutil.disk_usage(ai_dir()).free
    if need > 0 and free < need * 1.02 + 200e6:
        raise VlmError(f"Not enough free space for {m.name}: it needs about {need / 1e9:.1f} GB more, the drive "
                       f"has {free / 1e9:.1f} GB free ({ai_dir()}).")
    sizes: dict[str, tuple[int, int]] = {}

    def each(name):
        def cb(done, total):
            sizes[name] = (done, total)
            if progress:
                d = sum(v[0] for v in sizes.values())
                t = sum(v[1] for v in sizes.values())
                # (before the second file starts, its size isn't known yet: estimate from the catalogue)
                if len(sizes) < len(files):
                    t = max(t, int(m.size_gb * 1e9))
                progress(d, t)
        return cb
    for name, dest in files:
        if os.path.isfile(dest):
            n = os.path.getsize(dest)
            sizes[name] = (n, n)
            continue
        url = urls[name]
        sha = expect[name][0]
        if not sha and url.startswith("https://huggingface.co/"):
            import logging
            logging.getLogger("udp").warning("no checksum given for %s – downloaded without checking", url)
        try:
            _download(url, dest, each(name), stop, f"{m.name} ({name})", sha)
        except VlmError as e:
            if "(404)" not in str(e) or m.rev == "main":
                raise
            url = _HF.format(repo=m.repo, rev="main", file=name)   # (that version was removed upstream)
            sha, _size = _expected(url) if url.startswith("https://huggingface.co/") else ("", 0)
            _download(url, dest, each(name), stop, f"{m.name} ({name})", sha)
    return gguf, proj


# ====================================================================== the server
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _die_with_parent():                     # Linux: llama-server ends if the helper process is killed
    try:
        import ctypes
        import signal
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)    # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001
        pass


class Server:
    """llama-server with one model, on 127.0.0.1 only. Use as a context manager."""

    def __init__(self, key: str, gpu: bool = True, ctx: int = 8192, url: str = ""):
        self.key, self.gpu, self.ctx = key, gpu, ctx
        self.proc: subprocess.Popen | None = None
        self.url = url                      # an already running server (tests)
        self.log_path = str(ai_dir() / "llama-server.log")
        self.key_ = ""
        self.last_finish = ""
        self.device = ""

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def start(self, timeout: float = 300, stop=None) -> None:
        if self.url:
            return
        exe = server_exe()
        if not exe:
            raise VlmError("The AI reader isn't set up yet – press “Download” in the OCR tool.")
        if not model_ready(self.key):
            raise VlmError(f"The model {MODELS[self.key].name} isn't downloaded yet – press “Download” in "
                           "the OCR tool.")
        gguf, proj = model_files(self.key)
        port = _free_port()
        self.key_ = base64.urlsafe_b64encode(os.urandom(18)).decode()   # (other programs on the PC can't use it)
        cmd = [exe, "-m", gguf, "--mmproj", proj, "--host", "127.0.0.1", "--port", str(port),
               "-c", str(self.ctx), "-np", "1", "--no-webui", "--reasoning", "off", "--temp", "0",
               *MODELS[self.key].args]
        env = dict(os.environ, LLAMA_API_KEY=self.key_)     # (in its environment, not on its command line)
        if not self.gpu:
            cmd += ["-ngl", "0", "--no-mmproj-offload", "-dev", "none"]
        log = open(self.log_path, "wb")
        try:
            from .tools import popen
            self.proc = popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                              creationflags=NO_WINDOW, cwd=os.path.dirname(exe), env=env,
                              preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None)
        except OSError as e:
            raise VlmError(f"Windows or an antivirus program didn't let the AI reader start ({e.strerror or e}). "
                           f"Allow “{os.path.basename(exe)}” in the antivirus, or press Remove and Download "
                           "again in AI reader settings.") from None
        finally:
            log.close()
        self.url = f"http://127.0.0.1:{port}"
        import httpx
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if stop is not None and stop.is_set():
                self.stop()
                raise InterruptedError("Stopped")
            if self.proc.poll() is not None:
                tail = self.log_tail()
                hint = (" The graphics card has too little memory for this model: untick “Use the graphics card” "
                        "or choose a smaller model in AI reader settings." if re.search(
                            r"out of memory|alloc|vk::|cuda", tail, re.I) else
                        " Try untick “Use the graphics card”, or Remove and Download the model again.")
                self.proc = None
                raise VlmError("The AI reader couldn't start." + hint + " (" + tail + ")")
            try:
                if httpx.get(self.url + "/health", timeout=2, trust_env=False).status_code == 200:
                    self.device = self._device()
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        self.stop()
        raise VlmError("The AI reader took too long to start: " + self.log_tail())

    def _device(self) -> str:
        """What it runs on, for the status line."""
        if not self.gpu:
            return "CPU (graphics card switched off)"
        gpus = list_devices()
        return f"graphics card – {gpus[0]}" if gpus else "CPU (no graphics card llama.cpp can use was found)"

    def log_tail(self, n: int = 6) -> str:
        try:
            lines = open(self.log_path, encoding="utf-8", errors="replace").read().strip().splitlines()
        except OSError:
            return "(no log)"
        keep = [ln for ln in lines if re.search(r"error|fail|cannot|unable|out of memory", ln, re.I)] or lines
        return " | ".join(keep[-n:])[:600]

    def stop(self) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(10)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            self.proc = None

    # ------------------------------------------------------------------ asking
    def ask(self, image: bytes, prompt: str, max_tokens: int = 400, response_format: dict | None = None
            ) -> tuple[str, list[tuple[bytes, float]]]:
        """Send one picture (PNG or JPEG) and a prompt. Returns (text, [(token bytes, probability), …]);
        self.last_finish says why it ended ("stop", or "length" when cut off)."""
        import httpx
        kind = "png" if image[:4] == b"\x89PNG" else "jpeg"
        body = {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/{kind};base64,"
                                                           + base64.b64encode(image).decode()}},
                {"type": "text", "text": prompt}]}],
            "temperature": 0, "max_tokens": max_tokens, "logprobs": True, "top_logprobs": 1,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if response_format:
            body["response_format"] = response_format
        try:
            r = httpx.post(self.url + "/v1/chat/completions", json=body, timeout=1800, trust_env=False,
                           headers={"Authorization": f"Bearer {self.key_}"} if self.key_ else None)
        except httpx.HTTPError as e:
            raise VlmError(f"The AI reader stopped answering: {e}. " + self.log_tail()) from e
        if r.status_code != 200:
            raise VlmError(f"The AI reader refused the request ({r.status_code}): {r.text[:300]}")
        try:
            ch = r.json()["choices"][0]
            text = ch["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise VlmError(f"The AI reader gave an answer the app couldn't read: {r.text[:200]}") from None
        self.last_finish = ch.get("finish_reason") or ""
        toks = []
        for t in ((ch.get("logprobs") or {}).get("content") or []):
            try:
                # the exact bytes: a token's "token" text loses letters cut between two tokens (Hindi, Bengali)
                raw = bytes(t["bytes"]) if isinstance(t.get("bytes"), list) else str(t["token"]).encode()
                toks.append((raw, math.exp(float(t["logprob"]))))
            except (KeyError, TypeError, ValueError):
                continue
        return text, toks


# ====================================================================== answers
def clean(text: str) -> str:
    """Strip what models add around the answer (quotes, code fences, 'Text:' labels, thinking tags)."""
    t = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    t = re.sub(r"^```[a-z]*\s*|\s*```$", "", t.strip())
    t = re.sub(r"^transcription\s*:\s*", "", t, flags=re.I)  # (a label the model adds – not "Answer:" etc.,
    t = t.strip()                                              #  which people write themselves)
    if len(t) >= 2 and t[0] == "«" and t[-1] == "»":
        t = t[1:-1].strip()
    return t
