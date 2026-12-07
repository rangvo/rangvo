"""Phase 37: how up to date is everything the app is built with? Run it before a release.

    .venv\\Scripts\\python.exe scripts\\check_components.py          (report on screen and in components-report.txt)

It only looks – it changes nothing:
  1. every package of the app: the version installed / pinned in constraints.txt and the newest on PyPI;
  2. known security problems in those versions (OSV database, osv.dev – the same data pip-audit uses);
  3. the programs fetched by setup: the pinned FFmpeg, mpv and 7-Zip builds and the newest release on GitHub.
Moving to a newer version stays a decision: change constraints.txt (or the pinned address + SHA-256 in
scripts/get_ffmpeg.ps1, udp/mpv_setup.py), run setup.bat and the tests, then build."""
from __future__ import annotations

import json
import re
import sys
import urllib.request
from importlib import metadata
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
UA = {"User-Agent": "UniversalDownloaderPro-components-check"}
PROGRAMS = [   # (name, GitHub repository, how the pinned version is found in our files)
    ("FFmpeg (Gyan essentials)", "GyanD/codexffmpeg", APP / "scripts" / "get_ffmpeg.ps1", r"download/([0-9.]+)/"),
    ("mpv (shinchiro build)", "shinchiro/mpv-winbuild-cmake", APP / "udp" / "mpv_setup.py", r"download/(\d{8})/"),
    ("7-Zip 7zr", "ip7z/7zip", APP / "udp" / "mpv_setup.py", r"7zip/releases/download/([0-9.]+)/"),
]


def _get_json(url: str, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={**UA, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 (fixed https addresses)
        return json.load(r)


def _pins() -> dict:
    out = {}
    f = APP / "constraints.txt"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*==\s*([^\s;#]+)", line)
            if m:
                out[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return out


def _wanted() -> list[str]:
    names = []
    for req in ("requirements.txt", "requirements-handwriting.txt"):
        f = APP / req
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                m = re.match(r"\s*([A-Za-z0-9_.\-]+)", line)
                if m and not line.strip().startswith("#") and m.group(1).lower() not in (n.lower() for n in names):
                    names.append(m.group(1))
    return names


def _vt(v: str):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.+-]", v)[:4])


def main() -> int:
    pins = _pins()
    lines = ["Components check", "=" * 60, "", "PYTHON PACKAGES  (installed / pinned / newest on PyPI)", "-" * 60]
    queries = []
    for name in _wanted():
        key = re.sub(r"[-_.]+", "-", name).lower()
        try:
            inst = metadata.version(name)
        except metadata.PackageNotFoundError:
            inst = "not installed"
        try:
            newest = _get_json(f"https://pypi.org/pypi/{name}/json")["info"]["version"]
        except Exception as e:  # noqa: BLE001
            newest = f"? ({e.__class__.__name__})"
        flag = "  ← newer available" if inst[:1].isdigit() and newest[:1].isdigit() and _vt(newest) > _vt(inst) else ""
        lines.append(f"{name:28} {inst:16} {pins.get(key, '-'):16} {newest}{flag}")
        if inst[:1].isdigit():
            queries.append({"package": {"name": name, "ecosystem": "PyPI"}, "version": inst})
    lines += ["", "KNOWN SECURITY PROBLEMS (osv.dev)", "-" * 60]
    try:
        res = _get_json("https://api.osv.dev/v1/querybatch", {"queries": queries}, timeout=60)
        found = 0
        for q, r in zip(queries, res.get("results", [])):
            ids = [v.get("id") for v in r.get("vulns", []) or []]
            if ids:
                found += 1
                lines.append(f"{q['package']['name']} {q['version']}: {', '.join(ids[:8])}"
                             f"{' …' if len(ids) > 8 else ''}  (details: https://osv.dev/vulnerability/{ids[0]})")
        if not found:
            lines.append("none known for the installed versions")
    except Exception as e:  # noqa: BLE001
        lines.append(f"couldn't ask osv.dev: {e}")
    lines += ["", "PROGRAMS FETCHED BY SETUP  (pinned / newest release)", "-" * 60]
    for title, repo, src, rx in PROGRAMS:
        pinned = "?"
        try:
            m = re.search(rx, src.read_text(encoding="utf-8"))
            pinned = m.group(1) if m else "?"
        except OSError:
            pass
        try:
            newest = _get_json(f"https://api.github.com/repos/{repo}/releases/latest").get("tag_name", "?")
        except Exception as e:  # noqa: BLE001
            newest = f"? ({e.__class__.__name__} – GitHub allows 60 checks an hour)"
        lines.append(f"{title:28} {pinned:16} {newest}")
    lines += ["", "To move to a newer version: change constraints.txt (or the pinned address and SHA-256), run "
              "setup.bat and run_tests.bat, then build_exe.bat."]
    text = "\n".join(lines)
    print(text)
    (APP / "components-report.txt").write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
