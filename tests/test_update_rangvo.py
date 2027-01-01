"""31 Dec 2026 – "Update Rangvo" (udp/self_update.py) against a pretend GitHub on this PC: a good update, a wrong checksum, a wrong
signature, stopped half-way, a new version that doesn't start, a file in use, no internet, no space. The change-over is the real one:
the .bat runs, with a tiny program (made with Windows' own compiler) in the place of Rangvo.exe."""
import base64
import hashlib
import http.server
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from udp import self_update as su

from .test_phase34 import app, pump  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import make_release_zip  # noqa: E402
import make_update_file  # noqa: E402

CSC = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
needs_win = pytest.mark.skipif(not CSC.exists(), reason="Windows' own compiler isn't on this PC")
PROGRAM = """using System; using System.IO; using System.Threading;
class P { static int Main(string[] a) {
  string d = AppDomain.CurrentDomain.BaseDirectory;
  File.AppendAllText(Path.Combine(d, "ran.log"), "VERSION " + string.Join(" ", a) + "\\r\\n");
  if (!GOOD) return 1;
  if (a.Length > 0 && a[0] == "--after-update") { Thread.Sleep(300); File.WriteAllText(Path.Combine(d, "_update", "started.txt"), "x"); }
  return 0; } }"""


@pytest.fixture(scope="module")
def programs(tmp_path_factory):
    d = tmp_path_factory.mktemp("exe")
    out = {}
    for name, version, good in (("old", "1", "true"), ("new", "2", "true"), ("broken", "2", "false")):
        src = d / f"{name}.cs"
        src.write_text(PROGRAM.replace("VERSION", version).replace("GOOD", good), encoding="ascii")
        subprocess.run([str(CSC), "/nologo", "/target:winexe", f"/out:{d / name}.exe", str(src)], check=True, capture_output=True)
        out[name] = (d / f"{name}.exe").read_bytes()
    return out


BIG = random.Random(7).randbytes(3_000_000)


def _tree(base: Path, files: dict) -> Path:
    for p, data in files.items():
        (base / p).parent.mkdir(parents=True, exist_ok=True)
        (base / p).write_bytes(data)
    return base


def _all(base: Path) -> dict:
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*")
            if p.is_file() and not p.relative_to(base).as_posix().startswith("_update/")}


class Hub:
    """The pretend GitHub: a list of releases and their files, with ranges, able to cut a download off."""

    def __init__(self):
        self.files, self.asked, self.sent, self.cut, self.ranges, self.tag = {}, [], 0, 0, True, "v2"
        hub = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                hub.asked.append(self.path)
                name = self.path.split("/")[-1].split("?")[0]
                data = hub.releases() if name == "releases" else hub.files.get(name)
                if data is None:
                    self.send_error(404)
                    return
                a, b, r = 0, len(data) - 1, self.headers.get("Range")
                if r and hub.ranges:
                    x, _, y = r.split("=")[1].partition("-")
                    a, b = int(x), min(int(y or b), b)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(b - a + 1))
                self.end_headers()
                part = data[a:b + 1]
                if hub.cut and name.endswith(".zip") and len(part) > hub.cut:
                    part, hub.cut = part[:hub.cut], 0
                    self.close_connection = True
                try:
                    for i in range(0, len(part), 1 << 16):
                        self.wfile.write(part[i:i + (1 << 16)])
                        if name.endswith(".zip"):
                            hub.sent += len(part[i:i + (1 << 16)])
                except OSError:
                    self.close_connection = True
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def releases(self):
        rel = {"tag_name": self.tag, "draft": False, "prerelease": True, "html_url": "https://github.com/rangvo/rangvo/releases/tag/v2",
               "assets": [{"name": n, "browser_download_url": f"{self.url}/dl/{n}"} for n in self.files]}
        old = {"tag_name": "v0.9-preview", "draft": False, "prerelease": True, "assets": [{"name": "Rangvo.zip", "browser_download_url": "x"}]}
        return json.dumps([rel, old]).encode()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from Cryptodome.PublicKey import ECC

    from udp import finder
    key = ECC.generate(curve="ed25519")
    (tmp_path / "test.pem").write_text(key.export_key(format="PEM"), encoding="ascii")
    monkeypatch.setattr(finder, "CATALOG_KEY", base64.b64encode(key.public_key().export_key(format="raw")).decode())
    h = Hub()
    monkeypatch.setattr(su, "RELEASES", h.url + "/releases?per_page=20")
    monkeypatch.setattr(su, "_allowed", lambda u: u.host == "127.0.0.1")
    monkeypatch.setattr(su, "PAUSE", 0.01)
    monkeypatch.setattr(su, "SPARE", 0)
    yield h
    h.srv.shutdown()


OLD = {"_internal/base.dll": b"same" * 9000, "_internal/big.bin": BIG, "_internal/code.pyz": b"one" * 5000, "_internal/gone.dll": b"old",
       "bin/tool.exe": b"tool", "old_part/x.txt": b"only the old one has it"}
NEW = {"_internal/base.dll": b"same" * 9000, "_internal/big.bin": BIG, "_internal/code.pyz": b"two" * 5000, "_internal/sub/more.dll": b"more" * 99,
       "bin/tool.exe": b"tool", "new_part/y.txt": b"only the new one has it"}
MINE = {"engines/kept.bin": b"the user's engine", "packs.ini.applied": b"[packs]", "bin/fetched.dll": b"fetched by the app"}


def _release(tmp_path, hub, exe: bytes, files=NEW, version="99.0.0") -> Path:
    base = _tree(tmp_path / "build" / "Rangvo", {**files, "Rangvo.exe": exe})
    data = make_release_zip.list_files(base)
    (base / "files.json").write_bytes(data)
    (tmp_path / "build" / "rangvo-files.json").write_bytes(data)
    pack = tmp_path / "build" / "Rangvo-test.zip"
    make_release_zip.make(base, pack)
    up = make_update_file.make(pack, "* a new thing", version, "9 Test", "1 Jan 2027")
    make_update_file.sign(tmp_path / "test.pem", up)
    for p in (pack, tmp_path / "build" / "rangvo-files.json", up, up.with_name(up.name + ".sig")):
        hub.files[p.name] = p.read_bytes()
    return pack


def _mine(tmp_path, exe: bytes) -> Path:
    base = _tree(tmp_path / "my place" / "Rangvo", {**OLD, "Rangvo.exe": exe})
    (base / "files.json").write_bytes(make_release_zip.list_files(base))
    return _tree(base, MINE)


def _wait(what, s=40):
    end = time.time() + s
    while time.time() < end:
        if what():
            return True
        time.sleep(0.1)
    return False


def _log(base):
    try:
        return (base / "_update" / "update_log.txt").read_text(encoding="ascii", errors="replace")
    except OSError:
        return ""


@needs_win
def test_a_good_update_changes_over_and_starts(tmp_path, hub, programs):
    pack = _release(tmp_path, hub, programs["new"])
    base = _mine(tmp_path, programs["old"])
    up = su.check(mine="2.67.0")
    assert up.version == "99.0.0" and up.notes == "* a new thing" and su.check(mine="99.0.0") is None
    told = []
    r = su.prepare(up, base, tell=lambda t, p: told.append((t, p)))
    assert hub.sent < 400_000 < pack.stat().st_size                                 # (only what changed, not the 3 MB that didn't)
    assert told[-1] == ("Ready.", 1.0) and [p for _t, p in told] == sorted(p for _t, p in told)
    assert _all(base) == {**OLD, "Rangvo.exe": programs["old"], **MINE, "files.json": (base / "files.json").read_bytes()}    # (nothing yet)
    assert su.ready(base)["version"] == "99.0.0" and r["items"][-1] == "Rangvo.exe"
    p = subprocess.Popen(["ping", "-n", "4", "127.0.0.1"], stdout=subprocess.DEVNULL)   # (the running Rangvo: closes in 3 seconds)
    c = su.change_over(base, p.pid, seconds=20, tries=5)
    time.sleep(1.0)
    assert (base / "old_part").exists() and p.poll() is None                        # (it waits)
    assert c.wait(40) == 0, _log(base)
    now = _all(base)
    assert now.pop("ran.log").split() == [b"2", b"--after-update"]
    want = {**NEW, "Rangvo.exe": programs["new"], **MINE}
    assert {k: v for k, v in now.items() if k != "files.json"} == want
    assert (base / "_update" / "old" / "old_part" / "x.txt").exists()
    su.tidy(base)
    assert not (base / "_update").exists()


@needs_win
def test_a_new_version_that_doesnt_start_gives_the_old_one_back(tmp_path, hub, programs):
    _release(tmp_path, hub, programs["broken"])
    base = _mine(tmp_path, programs["old"])
    before = _all(base)
    su.prepare(su.check(mine="2.67.0"), base)
    c = su.change_over(base, 999999, seconds=3, tries=3)
    assert c.wait(60) == 1
    assert _wait(lambda: b"--update-failed" in (base / "ran.log").read_bytes()), _log(base)
    now = _all(base)
    assert [x for x in now.pop("ran.log").decode().split("\r\n") if x] == ["2 --after-update", "1 --update-failed"]
    assert now == before
    assert "did not start" in su.why_failed(base) and not (base / "_update").exists()


@needs_win
def test_a_file_in_use_gives_the_old_one_back(tmp_path, hub, programs):
    _release(tmp_path, hub, programs["new"])
    base = _mine(tmp_path, programs["old"])
    before = _all(base)
    su.prepare(su.check(mine="2.67.0"), base)
    with open(base / "bin" / "tool.exe", "rb"):
        c = su.change_over(base, 999999, seconds=5, tries=2)
        assert c.wait(60) == 1
    assert _wait(lambda: (base / "ran.log").exists())
    now = _all(base)
    assert now.pop("ran.log").split() == [b"1", b"--update-failed"]
    assert now == before and "in use" in su.why_failed(base)


@needs_win
def test_cut_off_in_the_middle_the_same_file_goes_on(tmp_path, hub, programs):
    """The PC goes off while the files change places: a double-click on finish_update.bat ends it."""
    _release(tmp_path, hub, programs["new"])
    base = _mine(tmp_path, programs["old"])
    su.prepare(su.check(mine="2.67.0"), base)
    bat = su.write_bat(base, su.ready(base), 20, 3)
    w = base / "_update"
    (w / "old").mkdir()
    os.replace(base / "_internal", w / "old" / "_internal")                         # (this much was done …)
    os.replace(w / "new" / "_internal", base / "_internal")
    os.replace(w / "new" / "new_part", base / "new_part")
    os.replace(base / "bin", w / "old" / "bin")
    assert subprocess.run(["cmd", "/c", str(bat)], capture_output=True, timeout=60).returncode == 0
    now = _all(base)
    now.pop("ran.log"), now.pop("files.json")
    assert now == {**NEW, "Rangvo.exe": programs["new"], **MINE}


def _nothing_changed(base, before):
    assert _all(base) == before and su.ready(base) is None


def test_a_wrong_checksum_is_refused(tmp_path, hub):
    pack = _release(tmp_path, hub, b"new exe")
    base = _mine(tmp_path, b"old exe")
    before = _all(base)
    build = tmp_path / "build" / "Rangvo"
    (build / "_internal" / "code.pyz").write_bytes(b"bad" * 5000)                   # (someone changed a file in the zip on the server)
    make_release_zip.make(build, pack)
    hub.files[pack.name] = pack.read_bytes()
    up = su.check(mine="2.67.0")
    up.zip["size"] = len(hub.files[pack.name])
    with pytest.raises(su.UpdateError, match="isn't the one that was signed"):
        su.prepare(up, base)
    _nothing_changed(base, before)
    hub.files["rangvo-files.json"] += b" "                                          # (or the list of files)
    with pytest.raises(su.UpdateError, match="isn't the one that was signed"):
        su.prepare(up, base)
    _nothing_changed(base, before)


def test_a_wrong_signature_is_refused(tmp_path, hub):
    _release(tmp_path, hub, b"new exe")
    good = hub.files[su.MANIFEST]
    hub.files[su.MANIFEST] = good.replace(b"99.0.0", b"99.0.1")
    with pytest.raises(su.UpdateError, match="signature"):
        su.check(mine="2.67.0")
    hub.files[su.MANIFEST] = good
    hub.files[su.SIGNATURE] = base64.b64encode(bytes(64))
    with pytest.raises(su.UpdateError, match="signature"):
        su.check(mine="2.67.0")


def test_a_release_without_an_update_file_is_no_update(tmp_path, hub):
    assert su.check(mine="2.67.0") is None                                          # (the release of 9 Dec 2026 has none)


def test_stopped_half_way_it_goes_on_where_it_was(tmp_path, hub):
    noise = {f"_internal/n{i}.bin": random.Random(i).randbytes(400_000) for i in range(8)}
    _release(tmp_path, hub, b"new exe", {**NEW, **noise})
    base = _mine(tmp_path, b"old exe")
    before = _all(base)
    up = su.check(mine="2.67.0")
    with pytest.raises(su.Stopped):
        su.prepare(up, base, stop=lambda: hub.sent > 2_500_000)
    _nothing_changed(base, before)
    done = sum(p.stat().st_size for p in (base / "_update" / "new" / "_internal").glob("n*.bin"))
    assert done >= 400_000
    hub.sent, hub.cut = 0, 700_000                                                  # (and the connection breaks once, too)
    r = su.prepare(up, base)
    assert su.ready(base) and hub.sent < 262_144 * 3 + 3_200_000 - done + 700_000, (hub.sent, done, r)
    for n, data in noise.items():
        assert (base / "_update" / "new" / n).read_bytes() == data


def test_a_server_that_only_gives_the_whole_file_works_too(tmp_path, hub):
    _release(tmp_path, hub, b"new exe")
    base = _mine(tmp_path, b"old exe")
    hub.ranges = False
    su.prepare(su.check(mine="2.67.0"), base)
    assert (base / "_update" / "new" / "_internal" / "code.pyz").read_bytes() == NEW["_internal/code.pyz"]
    assert not (base / "_update" / "whole.zip").exists()


def test_no_internet_and_no_space_break_nothing(tmp_path, hub, monkeypatch):
    _release(tmp_path, hub, b"new exe")
    base = _mine(tmp_path, b"old exe")
    before = _all(base)
    up = su.check(mine="2.67.0")
    real = su.shutil.disk_usage
    monkeypatch.setattr(su.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    with pytest.raises(su.UpdateError, match="Not enough space"):
        su.prepare(up, base)
    _nothing_changed(base, before)
    monkeypatch.setattr(su.shutil, "disk_usage", real)
    hub.srv.shutdown()
    hub.srv.server_close()
    with pytest.raises(su.UpdateError, match="No connection"):
        su.prepare(up, base)
    with pytest.raises(su.UpdateError, match="No connection"):
        su.check(mine="2.67.0")
    _nothing_changed(base, before)


def test_only_githubs_own_addresses_and_safe_paths():
    import httpx
    ok = ("https://api.github.com/x", "https://github.com/rangvo", "https://release-assets.githubusercontent.com/a")
    no = ("http://github.com/x", "https://github.com.evil.example/x", "https://evilgithub.com/", "https://example.com", "https://githubusercontent.com.x.org")
    assert all(su._allowed(httpx.URL(u)) for u in ok) and not any(su._allowed(httpx.URL(u)) for u in no)
    h = hashlib.sha256(b"").hexdigest()
    for p in ("../x", "a/../../x", "/x", "C:/x", "a\\b", "_update/x", "a//b", "%TEMP%/x", 'a"b/x', ""):
        with pytest.raises(su.UpdateError):
            su.read_list(json.dumps({"files": {p: {"s": 0, "h": h}}}).encode())


def test_the_change_over_file_is_plain_to_read(tmp_path):
    (tmp_path / "_update").mkdir()
    t = su.write_bat(tmp_path, {"version": "2.68.0 & calc", "items": ["_internal", "Rangvo.exe"]}).read_text(encoding="ascii")
    assert "& calc" not in t and "powershell" not in t.lower() and "/b /min" not in t.lower() and max(map(len, t.splitlines())) < 160
    with pytest.raises(su.UpdateError):
        su.write_bat(tmp_path, {"version": "1", "items": ['x" & calc "']})


def test_the_page_says_what_kind_of_copy_it_is_and_asks_nothing_by_itself(app, tmp_path, hub, monkeypatch):  # noqa: F811
    from udp.config import Settings
    from udp.gui.update_box import UpdateBox
    monkeypatch.setattr(su, "kind", lambda folder=None: "source")
    w = UpdateBox(Settings())
    w.show()
    pump(app, 0.2)
    assert "source code" in w.state.text() and "setup.bat" in w.state.text() and not w.look_b.isVisible() and not hub.asked
    w.close()
    _release(tmp_path, hub, b"new exe")
    base = _mine(tmp_path, b"old exe")
    monkeypatch.setattr(su, "kind", lambda folder=None: "portable")
    monkeypatch.setattr(su, "root", lambda: base)
    w = UpdateBox(Settings())
    w.show()
    pump(app, 0.3)
    assert w.look_b.isVisible() and not w.go_b.isVisible() and not hub.asked        # (nothing is asked without the button)
    w.look_b.click()
    assert _pumped(app, w.go_b.isVisible)
    assert "99.0.0" in w.state.text() and "a new thing" in w.notes.toPlainText()
    w.go_b.click()
    assert _pumped(app, w.now_b.isVisible), w.state.text()
    ran = []
    monkeypatch.setattr(su, "change_over", lambda *a, **k: ran.append(1))
    w.now_b.click()
    assert ran == [1]
    w.close()
    w = UpdateBox(Settings())                                                        # (opened again: the fetched version still waits)
    assert w.now_b.isVisibleTo(w) and not w.look_b.isVisibleTo(w)


def _pumped(app, what, s=15):  # noqa: F811
    end = time.time() + s
    while time.time() < end:
        pump(app, 0.05)
        if what():
            return True
    return False
