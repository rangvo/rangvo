"""1 Jan 2027: the setup file and the words on GitHub – both belong to the same version as the zip."""
import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "scripts"))
import make_setup as ms  # noqa: E402


def test_the_setup_file_holds_what_the_zip_holds(tmp_path):
    d = tmp_path / "Rangvo"
    (d / "bin").mkdir(parents=True)
    for n in ("Rangvo.exe", "bin/a.dll"):
        (d / n).write_bytes(n.encode())
    files = {n: {"s": len(n), "h": hashlib.sha256(n.encode()).hexdigest()} for n in ("Rangvo.exe", "bin/a.dll")}
    listed = tmp_path / "rangvo-files.json"
    listed.write_text(json.dumps({"v": 1, "files": files}), encoding="utf-8")
    (d / "files.json").write_text("{}", encoding="utf-8")                      # (the list itself isn't in the list)
    assert ms.differences(d, listed) == []
    (d / "bin" / "a.dll").write_bytes(b"bin/a.dlX")                            # (same size, another content)
    (d / "log.txt").write_text("x", encoding="utf-8")
    (d / "Rangvo.exe").unlink()
    assert ms.differences(d, listed) == ["missing: Rangvo.exe", "not in the zip: log.txt", "changed: bin/a.dll"]


def test_it_is_named_after_the_release_and_made_after_the_zip():
    assert ms.name("0.9.1 Preview") == "Rangvo-0.9.1-preview-setup.exe"
    bat = (APP / "build_exe.bat").read_text(encoding="utf-8")
    assert bat.index("make_release_zip.py") < bat.index("scripts\\make_setup.py")     # (files.json must be inside)
    iss = ms.ISS.read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss and "PrivilegesRequiredOverridesAllowed=dialog" not in iss    # (no extra question)
    assert "function InitializeUninstall" in iss and "StillRunning" in iss       # (never half removed while it runs)


def test_the_words_on_github_fit_the_version():
    pub = APP.parent / "publish"
    if not (pub / "publish.py").is_file():
        pytest.skip("only in the owner's folder")
    from udp import RELEASE
    tag = "v" + RELEASE.lower().replace(" ", "-")
    links = re.findall(r"releases/download/([^/]+)/([^)\s]+)", (pub / "public" / "README.md").read_text(encoding="utf-8"))
    assert links and all(a == tag and b == ms.name(RELEASE) for a, b in links), links
    a = [x for x in (pub / "about.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(a) == 2 and len(a[0]) <= 350 and len(a[1].split()) <= 20
    assert {"{setup}", "{zip}", "{setup_mb}", "{zip_mb}"} <= set(re.findall(r"\{\w+\}", (pub / "download.md").read_text(encoding="utf-8")))


def test_the_readme_says_what_the_tool_choice_really_does():
    """1 Jan 2027: the choice of tools was missing in the README; what it says now is read from the app's own list."""
    readme = APP.parent / "publish" / "public" / "README.md"
    if not readme.is_file():
        readme = APP / "README.md"                                             # (the public copy has it beside udp)
    text = readme.read_text(encoding="utf-8")
    from udp import packs
    names = {"downloads": "Downloads", "grabber": "Link Grabber", "search": "Find Files", "video": "Video & Audio", "images": "Images",
             "pdf": "PDF Tools", "player": "Player", "library": "Library & Reader"}
    part = text[text.index("## Show only the tools you need"):text.index("## What is in it")]
    for key in ("reader_pdf", "media", "creator"):
        title, members = packs.PRESETS[key]
        row = next(x for x in part.splitlines() if x.startswith("| ") and f"**{title}**" in x).split("|")[2]
        shown = {names[p] for m in members for p in packs.BY_ID[m].pages if p in names}
        assert shown == {x.strip() for x in row.split(",")}, (title, shown)
    assert "Features & engines" in part and "doesn't make the download" in part
