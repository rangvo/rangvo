import hashlib
import os
import tarfile
import time
import zipfile
from pathlib import Path

import py7zr
import pyzipper
import pytest

from udp.converter import ConverterQueue
from udp.db import Database
from udp.manager import DownloadManager
from udp.models import DownloadItem, Status
from udp.postprocess import (ChecksumError, PasswordError, PostProcessor, extract_archive,
                             is_archive, parse_expected, verify_checksum)

from .conftest import Handler


def make_tree(root: Path):
    (root / "docs").mkdir(parents=True)
    (root / "a.txt").write_text("hello")
    (root / "docs" / "b.txt").write_text("world")


def test_zip_plain_and_aes_password(tmp_path):
    src = tmp_path / "src"
    make_tree(src)
    plain = tmp_path / "plain.zip"
    with zipfile.ZipFile(plain, "w") as z:
        z.write(src / "a.txt", "a.txt")
        z.write(src / "docs" / "b.txt", "docs/b.txt")
    out = extract_archive(str(plain))
    assert Path(out, "docs", "b.txt").read_text() == "world"
    aes = tmp_path / "secret.zip"
    with pyzipper.AESZipFile(aes, "w", compression=pyzipper.ZIP_DEFLATED,
                             encryption=pyzipper.WZ_AES) as z:
        z.setpassword(b"s3cret")
        z.writestr("a.txt", "hello")
    with pytest.raises(PasswordError):
        extract_archive(str(aes), ["wrong"])
    assert not (tmp_path / "secret").exists()          # nothing half-extracted
    out = extract_archive(str(aes), ["wrong", "s3cret"])
    assert Path(out, "a.txt").read_text() == "hello"


def test_7z_with_password_and_tar(tmp_path):
    src = tmp_path / "src"
    make_tree(src)
    arc = tmp_path / "pack.7z"
    with py7zr.SevenZipFile(arc, "w", password="pw123") as z:
        z.writeall(src, "pack")
    with pytest.raises(PasswordError):
        extract_archive(str(arc), [])
    out = extract_archive(str(arc), ["pw123"])
    assert Path(out, "a.txt").read_text() == "hello"       # single top folder not nested twice
    tgz = tmp_path / "t.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(src, arcname="stuff")
    out = extract_archive(str(tgz))
    assert Path(out, "stuff", "docs", "b.txt").exists()


def test_zip_slip_is_blocked(tmp_path):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../../escaped.txt", "x")
    with pytest.raises(ValueError, match="Unsafe"):
        extract_archive(str(evil))
    assert not (tmp_path.parent / "escaped.txt").exists()


def test_archive_detection():
    assert is_archive("a.zip") and is_archive("b.tar.gz") and is_archive("c.part1.rar")
    assert is_archive("d.7z.001")
    assert not is_archive("c.part2.rar") and not is_archive("d.7z.002") and not is_archive("x.mp4")


def test_checksum(tmp_path):
    f = tmp_path / "f.bin"
    f.write_bytes(b"abc")
    sha = hashlib.sha256(b"abc").hexdigest()
    md5 = hashlib.md5(b"abc").hexdigest()
    assert verify_checksum(str(f), f"sha256:{sha}") and verify_checksum(str(f), md5)
    assert not verify_checksum(str(f), "sha256:" + "0" * 64)
    assert parse_expected("SHA256 = " + sha) == ("sha256", sha)
    with pytest.raises(ValueError):
        parse_expected("nonsense")


def test_pipeline_extract_checksum_convert(server, settings, tmp_path, sample_video):
    # a zip served over HTTP, downloaded, verified, auto-extracted and archive deleted
    buf = tmp_path / "bundle.zip"
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("inside/readme.txt", "hi")
    data = buf.read_bytes()
    Handler.static["/pp/bundle.zip"] = (data, "application/zip")
    Handler.static["/pp/other.zip"] = (data, "application/zip")
    Handler.static["/pp/clip.mp4"] = (sample_video.read_bytes(), "video/mp4")
    settings.auto_extract = True
    settings.delete_archive_after_extract = True
    settings.use_gpu = False
    db = Database(tmp_path / "p.db")
    conv = ConverterQueue(settings, db)
    m = DownloadManager(settings, db)
    m.postprocessors.append(PostProcessor(conv))
    good = m.add(f"{server}/pp/bundle.zip",
                 expected_checksum="sha256:" + hashlib.sha256(data).hexdigest())
    bad = m.add(f"{server}/pp/other.zip", expected_checksum="md5:" + "0" * 32, auto_extract=False)
    vid = m.add(f"{server}/pp/clip.mp4", convert_preset="mp3")
    end = time.time() + 60
    while time.time() < end and not all(i.status in ("completed", "failed") for i in (good, bad, vid)):
        time.sleep(0.1)
    assert good.status == Status.COMPLETED.value and good.checksum_ok is True
    assert Path(good.output_files[0], "inside", "readme.txt").read_text() == "hi"
    assert not os.path.exists(good.path)                 # archive deleted after extract
    assert bad.checksum_ok is False and "Checksum" in bad.error
    assert conv.wait_idle(60)
    jobs = conv.list_jobs()
    assert len(jobs) == 1 and jobs[0].status == "completed" and jobs[0].output.endswith(".mp3")
    assert jobs[0].source_download == vid.id
    m.shutdown()
    conv.shutdown()
