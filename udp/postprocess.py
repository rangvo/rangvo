"""After a download finishes: verify checksum, move by folder rules, extract archives, convert (JDownloader-style).
The folder and convert rules are in udp/rules.py (Phase 24)."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import tarfile
from pathlib import Path

from .config import Settings
from .models import DownloadItem
from .system import NO_WINDOW
from .tools import extract_command, sevenzip_exe
from .utils import unique_path

log = logging.getLogger(__name__)

ARCHIVE_RE = re.compile(r"\.(zip|7z|rar|tar|tgz|tbz2|txz|tar\.gz|tar\.bz2|tar\.xz|001)$", re.I)
# later volumes of a multi-part archive: only the first part is extracted
LATER_PART_RE = re.compile(r"(\.part(?!0*1\.rar$)\d+\.rar|\.r\d\d|\.(7z|zip)\.(?!0*1$)\d+)$", re.I)


class PasswordError(Exception):
    pass


class ChecksumError(Exception):
    pass


class ArchiveTooBig(Exception):
    """The archive would unpack to far more than it is (a "zip bomb") or more than the disk holds – Phase 26."""


MAX_FILES = 100_000                 # files in one archive
MAX_RATIO = 200                     # unpacked size ÷ archive size, above BOMB_MIN
BOMB_MIN = 2 * 1024 ** 3            # (small archives may compress much better – e.g. text logs)


def _check_unpacked(path: str, dest: Path, sizes: list[int]) -> None:
    total, count = sum(max(0, n) for n in sizes), len(sizes)
    if count > MAX_FILES:
        raise ArchiveTooBig(f"The archive holds {count:,} files – not extracted (limit {MAX_FILES:,})")
    packed = max(1, os.path.getsize(path))
    if total > BOMB_MIN and total / packed > MAX_RATIO:
        raise ArchiveTooBig(f"The archive would unpack to {total / 1024 ** 3:.1f} GB from "
                            f"{packed / 1024 ** 2:.1f} MB – that looks like a 'zip bomb', so it was not extracted")
    import shutil
    try:
        free = shutil.disk_usage(dest).free
    except OSError:
        return
    if total > free:
        raise ArchiveTooBig(f"Not enough disk space to extract ({total / 1024 ** 3:.1f} GB needed)")


# ------------------------------------------------------------------ checksum
def file_hash(path: str, algo: str = "sha256") -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def parse_expected(value: str) -> tuple[str, str] | None:
    """'sha256:abc', 'md5 abc' or a bare hex digest (length decides the algorithm)."""
    v = (value or "").strip()
    if not v:
        return None
    m = re.match(r"^(md5|sha1|sha256|sha512)\s*[:= ]\s*([0-9a-fA-F]+)$", v, re.I)
    if m:
        return m.group(1).lower(), m.group(2).lower()
    by_len = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
    if re.fullmatch(r"[0-9a-fA-F]+", v) and len(v) in by_len:
        return by_len[len(v)], v.lower()
    raise ValueError("Checksum must look like 'sha256:<hex>' or a bare MD5/SHA1/SHA256/SHA512")


def verify_checksum(path: str, expected: str) -> bool:
    parsed = parse_expected(expected)
    if not parsed:
        return True
    algo, digest = parsed
    return file_hash(path, algo) == digest


# ------------------------------------------------------------------- extract
def is_archive(path: str) -> bool:
    return bool(ARCHIVE_RE.search(path)) and not LATER_PART_RE.search(path)


def _safe_target(dest: Path, name: str) -> Path:
    # (a real path check: "../dest2/x" no longer passes just because "dest2" starts with "dest" – Phase 26)
    root = dest.resolve()
    target = (dest / name).resolve()
    if target != root and not target.is_relative_to(root):
        raise ValueError(f"Unsafe path in archive: {name}")
    return target


def _extract_zip(path: str, dest: Path, passwords: list[str]) -> None:
    import pyzipper
    with pyzipper.AESZipFile(path) as zf:
        for info in zf.infolist():
            _safe_target(dest, info.filename)
        _check_unpacked(path, dest, [i.file_size for i in zf.infolist()])
        encrypted = any(i.flag_bits & 0x1 for i in zf.infolist())
        tries = [None] if not encrypted else [p for p in passwords if p] or [None]
        last: Exception | None = None
        for pw in tries:
            try:
                if pw:
                    zf.setpassword(pw.encode())
                zf.extractall(dest)
                return
            except RuntimeError as e:          # bad password
                last = e
            except Exception as e:  # noqa: BLE001
                if "password" in str(e).lower() or "Bad password" in str(e):
                    last = e
                    continue
                raise
        raise PasswordError("Archive is password-protected – add the password and retry") from last


def _extract_7z(path: str, dest: Path, passwords: list[str]) -> None:
    import py7zr
    tries = [None] + [p for p in passwords if p]
    last: Exception | None = None
    for pw in tries:
        try:
            with py7zr.SevenZipFile(path, mode="r", password=pw) as z:
                if z.needs_password() and not pw:
                    last = PasswordError("password needed")
                    continue
                for name in z.getnames():
                    _safe_target(dest, name)
                try:
                    _check_unpacked(path, dest, [int(getattr(f, "uncompressed", 0) or 0) for f in z.list()])
                except ArchiveTooBig:
                    raise
                except Exception:  # noqa: BLE001 - (older py7zr without list(): the other checks still apply)
                    log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
                z.extractall(path=dest)
                return
        except ArchiveTooBig:
            raise
        except (py7zr.exceptions.PasswordRequired, PasswordError) as e:  # type: ignore[attr-defined]
            last = e
        except Exception as e:  # noqa: BLE001 - wrong password shows up as CRC/LZMA errors
            last = e
            if pw is None and "password" not in str(e).lower():
                # not a password problem on the first (password-less) try
                if not passwords:
                    raise
    raise PasswordError("Archive is password-protected (or damaged) – add the password and retry") from last


def _extract_with_7z_exe(path: str, dest: Path, passwords: list[str]) -> None:
    exe = sevenzip_exe()
    if not exe:
        raise RuntimeError("RAR / multi-part archives need 7-Zip (https://7-zip.org) – install it "
                           "and retry")
    tries = [p for p in passwords if p] or [""]
    last = ""
    for pw in tries:
        cmd = extract_command(exe, path, str(dest), pw)
        r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
        if r.returncode == 0:
            return
        last = (r.stderr or r.stdout)[-300:]
        if "password" not in last.lower() and "encrypted" not in last.lower():
            break
    if "password" in last.lower() or "encrypted" in last.lower():
        raise PasswordError("Wrong or missing archive password")
    raise RuntimeError(f"7-Zip failed: {last.strip()}")


def extract_archive(path: str, passwords: list[str] | None = None,
                    dest_parent: str | None = None) -> str:
    """Extract into '<folder>/<archive name>/'. Returns the folder."""
    passwords = passwords or []
    name = os.path.basename(path)
    stem = re.sub(r"(\.part0*1)?\.(zip|7z|rar|tar\.gz|tar\.bz2|tar\.xz|tar|tgz|tbz2|txz|001)$", "",
                  name, flags=re.I)
    stem = re.sub(r"\.(7z|zip)$", "", stem, flags=re.I)
    dest = unique_path(dest_parent or os.path.dirname(path), stem or "extracted")
    dest.mkdir(parents=True)
    low = name.lower()
    try:
        if low.endswith(".zip"):
            _extract_zip(path, dest, passwords)
        elif low.endswith(".7z") and sevenzip_exe() is None:
            _extract_7z(path, dest, passwords)
        elif low.endswith(".7z"):
            try:
                _extract_7z(path, dest, passwords)
            except (PasswordError, ArchiveTooBig):
                raise
            except Exception:  # noqa: BLE001 - exotic 7z methods: let 7-Zip try
                _extract_with_7z_exe(path, dest, passwords)
        elif re.search(r"\.(tar|tgz|tbz2|txz|tar\.gz|tar\.bz2|tar\.xz)$", low):
            with tarfile.open(path) as tf:
                members = tf.getmembers()
                _check_unpacked(path, dest, [m.size for m in members if m.isfile()])
                tf.extractall(dest, filter="data")
        else:                                       # rar, .001 split archives
            _extract_with_7z_exe(path, dest, passwords)
    except BaseException:
        # leave nothing half-extracted behind
        import shutil
        shutil.rmtree(dest, ignore_errors=True)
        raise
    # If the archive had a single top folder, don't nest it twice.
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir() and entries[0].name == dest.name:
        inner = entries[0]
        tmp = dest.with_name(dest.name + "__tmp")
        inner.rename(tmp)
        dest.rmdir()
        tmp.rename(dest)
    return str(dest)


# ---------------------------------------------------------------- pipeline
class PostProcessor:
    """Registered on the DownloadManager; runs after every successful download."""

    def __init__(self, converter=None):
        self.converter = converter

    def __call__(self, item: DownloadItem, path: str, settings: Settings) -> None:
        # 1) checksum
        if item.expected_checksum:
            item.checksum_ok = verify_checksum(path, item.expected_checksum)
            if not item.checksum_ok:
                # Phase 26: the download fails and the file is set aside under a name that can't be double-clicked
                # into running by mistake ("setup.exe.checksum-failed")
                bad = str(unique_path(os.path.dirname(path), os.path.basename(path) + ".checksum-failed"))
                try:
                    os.replace(path, bad)
                    item.filename = os.path.basename(bad)
                    where = f" It was kept as {os.path.basename(bad)}."
                except OSError:
                    where = ""
                raise ChecksumError("Checksum does NOT match – the file may be corrupted or tampered." + where)
        # 1b) folder rules (single files only: a gallery's images stay together, a torrent may still be seeding)
        from . import rules
        from .models import Kind
        if settings.folder_rules and item.kind in (Kind.HTTP.value, Kind.MEDIA.value):
            rule = rules.match_folder(settings.folder_rules, item, path)
            if rule:
                path = rules.apply_folder_rule(rule, item, path, settings.download_dir)
                item.save_dir, item.filename = os.path.dirname(path), os.path.basename(path)
        # 2) extract
        do_extract = settings.auto_extract if item.auto_extract is None else item.auto_extract
        if do_extract and is_archive(path):
            pw = ([item.archive_password] if item.archive_password else []) + list(settings.archive_passwords)
            folder = extract_archive(path, pw)
            item.output_files.append(folder)
            if getattr(settings, "mark_of_web", True):
                # what came out of a downloaded archive is from the internet too (like Windows Explorer does it)
                from .system import mark_from_web
                n = 0
                for dp, _d, fs in os.walk(folder):
                    for f in fs:
                        if n >= 5000:
                            break
                        mark_from_web(os.path.join(dp, f), item.page_url or item.url, item.referer)
                        n += 1
            if settings.delete_archive_after_extract:
                try:
                    os.remove(path)
                except OSError:
                    log.warning("could not delete archive %s", path)
        # 3) convert (queued in the converter; download stays 'completed')
        if item.convert_preset and self.converter is not None and os.path.exists(path):
            from .converter import PRESETS, ConvertJob
            if item.convert_preset in PRESETS:
                job = ConvertJob([path], "convert", item.convert_preset, {}, "",
                                 source_download=item.id)
                self.converter.add(job)
        # 4) convert rules (when the download didn't ask for its own conversion)
        elif settings.convert_rules and self.converter is not None:
            files = [path] if item.kind != Kind.GALLERY.value else list(item.output_files)[:2000]
            for f in files:
                rule = rules.match_convert(settings.convert_rules, f)
                job = rules.convert_job_for(rule, f, item.id) if rule else None
                if job is not None:
                    self.converter.add(job)
