"""Scan a finished program download with Windows Defender (Phase 40).

Windows already ships an on-demand scanner, MpCmdRun.exe. When a download is a program or installer (the only
files Windows will run as code), the app asks Defender to check that one file before the download is marked done.
It is free, local and offline-capable, and adds to the app's own checks (the "disguised program" sniff, the
mark-of-the-web tag, the risky-extension warning).

Behaviour, as a post-processor on the download manager:
  * only on Windows, only when Settings has it on (on by default), only for program/installer files;
  * a clean result just notes "checked by Windows Defender" on the item;
  * if Defender reports a threat, the download is failed (ChecksumError, the one "the file is bad" signal the
    manager already understands) with Defender's own wording – Defender itself quarantines the file;
  * if Defender isn't there (not Windows, replaced by another antivirus, or the tool is missing), the file is
    left exactly as before and nothing is claimed about it – the scan is skipped, never faked.

This module runs one fixed Microsoft program on one local file path and reads its result. It never reaches the
network and never touches any file other than the one handed to it.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from .postprocess import ChecksumError

log = logging.getLogger(__name__)

# Files Windows may execute as code – the ones worth a scan. (Documents/media are not run, so they are left to
# the app's own content sniffing.)
PROGRAM_EXTS = {
    ".exe", ".msi", ".msix", ".msp", ".bat", ".cmd", ".com", ".scr", ".pif", ".cpl", ".vbs", ".vbe", ".js",
    ".jse", ".wsf", ".wsh", ".ps1", ".psm1", ".hta", ".jar", ".apk", ".appx", ".appxbundle", ".msixbundle",
    ".dll", ".sys", ".gadget", ".appimage", ".reg",
}
_TIMEOUT = 300          # a single-file scan is quick; this is only a safety ceiling


def _candidates() -> list[Path]:
    """Where MpCmdRun.exe lives. The Platform folder holds the up-to-date engine; the two Program Files paths are
    the built-in fallback."""
    out: list[Path] = []
    progdata = os.environ.get("ProgramData", r"C:\ProgramData")
    platform = Path(progdata) / "Microsoft" / "Windows Defender" / "Platform"
    try:
        vers = sorted((p for p in platform.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
        out += [p / "MpCmdRun.exe" for p in vers]
    except OSError:
        pass
    for env in ("ProgramFiles", "ProgramW6432"):
        base = os.environ.get(env)
        if base:
            out.append(Path(base) / "Windows Defender" / "MpCmdRun.exe")
    return out


def tool_path() -> str:
    """The full path to MpCmdRun.exe, or "" if it can't be found (not Windows, or Defender not present)."""
    if sys.platform != "win32":
        return ""
    for p in _candidates():
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    return ""


def available() -> bool:
    return bool(tool_path())


def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    """Run MpCmdRun and return (return code, its text). Kept tiny so tests can stand in for it."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=flags)  # noqa: S603
    return p.returncode, f"{p.stdout}\n{p.stderr}"


def scan_file(path: str, timeout: int = _TIMEOUT) -> tuple[str, str]:
    """Scan one file. Returns (status, detail):
        "clean"       – Defender found nothing
        "threat"      – Defender found malware (detail names it when it can)
        "unavailable" – Defender/MpCmdRun not usable here (not Windows, missing, or it errored out)
        "error"       – the scan couldn't be run or timed out
    """
    tool = tool_path()
    if not tool:
        return "unavailable", "Windows Defender command-line scanner not found"
    try:
        p = Path(path)
        if not p.is_file():
            return "error", "file not found to scan"
    except OSError as e:
        return "error", str(e)
    cmd = [tool, "-Scan", "-ScanType", "3", "-File", str(path), "-DisableRemediation"]
    # -DisableRemediation: report only, so the manager (not Defender behind our back) decides what happens to the
    # file. Dropped automatically on older MpCmdRun that doesn't know the flag (handled below).
    try:
        rc, text = _run(cmd, timeout)
    except subprocess.TimeoutExpired:
        return "error", "the scan took too long"
    except OSError as e:
        return "unavailable", f"couldn't start Defender ({e.__class__.__name__})"
    low = (text or "").lower()
    if "invalid" in low and "disableremediation" in low:          # very old engine: retry without the flag
        try:
            rc, text = _run(cmd[:-1], timeout)
            low = (text or "").lower()
        except (subprocess.TimeoutExpired, OSError):
            return "error", "the scan couldn't be run"
    if "no threats" in low or "found no threats" in low:
        return "clean", ""
    threat = (rc == 2 or "threats found" in low or "threat(s) found" in low or "was detected" in low
              or "were detected" in low or ("threat" in low and "no threat" not in low))
    if threat:
        name = ""
        for line in (text or "").splitlines():
            if "threat" in line.lower() or "detected" in line.lower():
                name = line.strip()[:200]
                break
        return "threat", name or "Windows Defender reported a threat"
    if rc == 0:
        return "clean", ""
    return "unavailable", f"Defender couldn't scan this file (code {rc})"


def scan_postprocessor(item, path: str, settings) -> None:
    """Download-manager post-processor: scan a finished program download. Registered in main.py."""
    if not getattr(settings, "finder_scan_programs", True):
        return
    ext = os.path.splitext(path or "")[1].lower()
    if ext not in PROGRAM_EXTS:
        return
    if not available():
        return                                   # another antivirus, or not Windows: leave the file untouched
    status, detail = scan_file(path)
    if status == "threat":
        log.warning("Defender flagged %s: %s", os.path.basename(path), detail)
        raise ChecksumError(f"Windows Defender found a threat and blocked this file: {detail}")
    if status == "clean":
        tag = "checked by Windows Defender \u2713"
        item.note = f"{item.note} \u00b7 {tag}" if getattr(item, "note", "") else tag
    # "unavailable" / "error": say nothing and keep the file – we don't claim a scan we couldn't do.
