"""31 Dec 2026 – what goes to GitHub: made for real into a folder of its own and searched. It fails if anything private is in it, and the
copy must be whole without the private page: its pages have Ctrl+1 … in the menu's order, without a gap. (Only where the publish folder
is, on the owner's PC.)"""
import fnmatch
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not (ROOT / "publish" / "make_public_copy.py").is_file(), reason="only on the owner's PC")


@pytest.fixture(scope="module")
def mpc(tmp_path_factory):
    sys.path.insert(0, str(ROOT / "publish"))
    try:
        import make_public_copy as m
    finally:
        sys.path.pop(0)
    was = m.OUT, m.REPORT
    d = tmp_path_factory.mktemp("public")
    m.OUT, m.REPORT = d / "Rangvo_public", d / "report.txt"
    yield m
    m.OUT, m.REPORT = was


def test_nothing_private_goes_up(mpc):
    assert mpc.main() == 0, mpc.REPORT.read_text(encoding="utf-8")
    names = [p.relative_to(mpc.OUT).as_posix() for p in mpc.OUT.rglob("*") if p.is_file()]
    assert len(names) > 300 and "udp/self_update.py" in names and "README.md" in names
    text = (mpc.OUT / "README.md").read_text(encoding="utf-8")
    assert "@SHOTS" not in text and not [n for n in re.findall(r"\]\((screenshots/[^)]+)\)", text) if n not in names]     # (its pictures are there)
    for bad in ("*.pem", "*.key", "*private*", "*finder_personal*", "*extra_page*", "*recorder*", "*studio_*", "keys/*", "test_pages/*",
                "_checks/*", "models/*", "*.onnx", "HANDOFF*", "PHASES*", "AGENTS*", "*notes.md"):
        assert not [n for n in names if fnmatch.fnmatch(n, bad)], bad


def test_a_private_word_a_path_and_an_address_stop_it(mpc, monkeypatch):
    real = mpc.public_files
    extra = mpc.OUT.parent / "x.py"
    word = mpc._private_words()[0]
    for text in (f"# {word}", "# C:" + "\\Users\\tk" + "abc\\x", "# G:" + "\\Coding" + "\\Rangvo", "# somebody@" + "gmail.com", mpc.NEVER_WORDS[1]):
        extra.write_text(text, encoding="utf-8")
        monkeypatch.setattr(mpc, "public_files", lambda: ([(extra, "udp/x.py")], []))
        assert mpc.main() == 1, text
        assert "udp/x.py" in mpc.REPORT.read_text(encoding="utf-8")
    monkeypatch.setattr(mpc, "public_files", real)
    assert mpc.main() == 0


def test_the_public_copy_is_whole_without_the_private_page(mpc):
    code = ("import os; os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
            "from udp import app_keys as a, commands, extra_tab, packs\n"
            "from udp.gui import main_window as m\n"
            "assert extra_tab.tab() is None\n"
            "pages = [k for _g, items in m.NAV for k, *_ in items]\n"
            "assert pages == [p for p, _a, _l in a.PAGES] and len(pages) == 8, pages\n"
            "assert [a.DEFAULTS[x][0] for _p, x, _l in a.PAGES] == [f'Ctrl+{n}' for n in range(1, 9)]\n"
            "assert {p for k in packs.PACKS for p in k.pages} <= set(pages)\n"
            "assert all(c.target.partition(':')[2] in pages for c in commands.COMMANDS if c.target.startswith('page:'))\n"
            "print('whole')")
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=str(mpc.OUT), capture_output=True, text=True, timeout=120)
    assert r.stdout.strip().endswith("whole"), r.stderr[-1500:]
