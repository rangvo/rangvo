"""Write the rebuild set (Phase 27): everything needed to recreate this exact app from Markdown files only.

    python scripts/make_rebuild_docs.py            (build_exe.bat runs it before every build)

Writes, next to the other project documents:
  rebuild/MANIFEST.md        every file of the project with its size and SHA-256, and one "set fingerprint"
  rebuild/SOURCE-NN.md       every text file verbatim (Python, JavaScript, .bat, requirements …)
  rebuild/ASSETS-NN.md       every binary file (icons, fonts) as base64
  MODULES.md                 a reference of every module, class, function, constant and settings field,
                             generated from the code itself (so it can't drift from it)

scripts/restore_from_rebuild.py turns the rebuild/ files back into the project and checks every SHA-256.
Only the Python standard library is used. The output is deterministic: running it twice on the same project gives
identical files (no dates inside), so a changed MANIFEST.md always means the code changed.
"""
from __future__ import annotations

import ast
import sys as _sys
_sys.dont_write_bytecode = True        # (reading udp/__init__.py must not leave __pycache__ behind)
import base64
import hashlib
import os
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]          # desktop_app/
ROOT = APP.parent                                  # the project folder (holds desktop_app/, .gitignore, init_git.bat)
OUT = APP / "rebuild"
PART_LIMIT = 170_000                               # characters per SOURCE part (one part = one comfortable read)
ASSET_LIMIT = 700_000                              # characters per ASSETS part

# never part of the rebuild set
SKIP_DIRS = {".venv", "venv", "dist", "build", "bin", "__pycache__", ".pytest_cache", ".ruff_cache", ".git",
             "rebuild", "node_modules", ".idea", ".vscode",
             "engines"}                                    # (Phase 74: downloaded engine versions, like bin\)
SKIP_FILES = {"browser_extension_firefox.zip",     # made by scripts/build_firefox_extension.py on every build
              "UniversalDownloaderPro.spec",       # written by PyInstaller on every build
              "components-report.txt",             # written by scripts/check_components.py (Phase 37)
              "packs.ini", "packs.ini.applied"}    # Phase 74: the installer's choice of packs on one PC
SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".part", ".udpart", ".tmp", ".pem", ".key",   # (keys: never)
                 ".pfx", ".p12"}                   # (Phase 77: a code-signing certificate – never)
# personal documents (handwriting benchmark pages, sample handwriting) – kept out on purpose: see REBUILD.md §6
SKIP_PREFIXES = ("desktop_app/tests/data/handwriting/",)
KEEP_EXCEPTIONS = {"desktop_app/tests/data/handwriting/bench/README.md"}
ROOT_FILES = (".gitignore", "init_git.bat")        # project-folder files outside desktop_app/

LANG = {".py": "python", ".js": "javascript", ".json": "json", ".bat": "bat", ".ps1": "powershell",
        ".html": "html", ".css": "css", ".txt": "text", ".iss": "ini", ".md": "markdown", ".toml": "toml",
        ".cfg": "ini", ".ini": "ini", ".sh": "bash", ".yml": "yaml", ".yaml": "yaml"}

# reading order of the SOURCE parts (a file goes into the first group whose test matches)
GROUPS = [
    ("Project, setup, build and scripts", lambda p: "/" not in p.removeprefix("desktop_app/")
     or p.startswith(("desktop_app/scripts/", "desktop_app/installer/")) or not p.startswith("desktop_app/")),
    ("Core modules (udp/)", lambda p: p.startswith("desktop_app/udp/") and p.count("/") == 2),
    ("Download engines (udp/engine/)", lambda p: p.startswith("desktop_app/udp/engine/")),
    ("User interface (udp/gui/)", lambda p: p.startswith("desktop_app/udp/gui/")),
    ("Browser extensions", lambda p: p.startswith("desktop_app/browser_extension")),
    ("Tests", lambda p: p.startswith("desktop_app/tests/")),
    ("Other", lambda p: True),
]


# ====================================================================== collecting
def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def wanted(r: str, p: Path) -> bool:
    if r in KEEP_EXCEPTIONS:
        return True
    if any(part in SKIP_DIRS for part in Path(r).parts[:-1]) or p.name in SKIP_FILES:
        return False
    if p.suffix.lower() in SKIP_SUFFIXES or r.startswith(SKIP_PREFIXES):
        return False
    # the project documents are the Markdown files themselves: they are handed over as they are
    if p.suffix.lower() == ".md" and (p.parent in (APP, APP / "docs")):
        return False
    return True


def collect() -> list[Path]:
    files = []
    for dp, dirs, fs in os.walk(APP):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(fs):
            p = Path(dp) / f
            if wanted(rel(p), p):
                files.append(p)
    for f in ROOT_FILES:
        p = ROOT / f
        if p.is_file():
            files.append(p)
    return sorted(files, key=lambda p: rel(p))


def is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ====================================================================== snapshot parts
def fence_for(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(4, longest + 1)


def file_block(r: str, data: bytes) -> str:
    text = data.decode("utf-8")
    ends = text.endswith("\n")
    crlf = "\r\n" in text
    body = text if ends else text + "\n"
    f = fence_for(text)
    lang = LANG.get(Path(r).suffix.lower(), "")
    return (f"### `{r}`\n\n"
            f"<!-- UDP-FILE path=\"{r}\" bytes={len(data)} sha256={sha(data)} encoding=utf-8 "
            f"newline_at_end={'yes' if ends else 'no'} crlf={'yes' if crlf else 'no'} -->\n"
            f"{f}{lang}\n{body}{f}\n\n")


def asset_block(r: str, data: bytes) -> str:
    b64 = base64.b64encode(data).decode("ascii")
    lines = "\n".join(b64[i:i + 76] for i in range(0, len(b64), 76))
    return (f"### `{r}`\n\n"
            f"<!-- UDP-FILE path=\"{r}\" bytes={len(data)} sha256={sha(data)} encoding=base64 -->\n"
            f"````base64\n{lines}\n````\n\n")


PART_HEAD = """# Rebuild set – {kind} part {n} of {total}

Generated by `scripts/make_rebuild_docs.py` – **do not edit by hand**. Each file below is copied byte for byte;
`scripts/restore_from_rebuild.py` (also printed in full in REBUILD.md) writes them back and checks every SHA-256
against `rebuild/MANIFEST.md`. Read REBUILD.md first.

Files in this part:
{listing}

---

"""


def pack(blocks: list[tuple[str, str, str]], limit: int) -> list[list[tuple[str, str, str]]]:
    """[(group, path, block)] -> parts; a file is never split; a new group starts a new part when the
    current one is already more than half full (keeps related files together)."""
    parts, cur, size, group = [], [], 0, None
    for g, r, b in blocks:
        if cur and (size + len(b) > limit or (g != group and size > limit // 2)):
            parts.append(cur)
            cur, size = [], 0
        cur.append((g, r, b))
        size += len(b)
        group = g
    if cur:
        parts.append(cur)
    return parts


def write_parts(prefix: str, kind: str, parts, entries: dict) -> list[str]:
    names = []
    for n, part in enumerate(parts, 1):
        name = f"{prefix}-{n:02d}.md"
        listing = "\n".join(f"- `{r}` ({g})" for g, r, _b in part)
        text = PART_HEAD.format(kind=kind, n=n, total=len(parts), listing=listing) + "".join(b for _g, _r, b in part)
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
        for _g, r, _b in part:
            entries[r]["part"] = name
        names.append(name)
    return names


# ====================================================================== manifest
def write_manifest(entries: dict, source_parts: list[str], asset_parts: list[str]) -> str:
    lines = [f"{r} {e['sha256']}" for r, e in sorted(entries.items())]
    fingerprint = sha("\n".join(lines).encode())
    total = sum(e["bytes"] for e in entries.values())
    rows = "\n".join(f"| `{r}` | {e['bytes']} | {e['kind']} | `{e['sha256']}` | {e['part']} |"
                     for r, e in sorted(entries.items()))
    from importlib import util
    sys.path.insert(0, str(APP))
    version = "?"
    try:
        spec = util.spec_from_file_location("udp_init", APP / "udp" / "__init__.py")
        mod = util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        version = mod.__version__
    except Exception:  # noqa: BLE001
        pass
    text = f"""# Rebuild set – manifest

Generated by `scripts/make_rebuild_docs.py` – **do not edit by hand**. Read REBUILD.md first.

| | |
|---|---|
| App version (`udp/__init__.py`) | **{version}** |
| Files | **{len(entries)}** ({sum(1 for e in entries.values() if e['kind'] == 'text')} text, {sum(1 for e in entries.values() if e['kind'] == 'binary')} binary) |
| Total size | {total:,} bytes |
| Set fingerprint | `{fingerprint}` |
| Source parts | {", ".join(source_parts)} |
| Asset parts | {", ".join(asset_parts) or "–"} |

The **set fingerprint** is the SHA-256 of the lines `<path> <sha256>` (sorted by path, joined with `\\n`). Two
projects with the same fingerprint have byte-identical files. `python scripts/restore_from_rebuild.py --check
<project folder>` computes it for an existing project.

Paths are relative to the project folder (the folder that holds `desktop_app/`). The project documents
(`desktop_app/*.md`, `desktop_app/docs/*.md`) are not listed: they are the Markdown files themselves.

| Path | Bytes | Kind | SHA-256 | Part |
|---|---:|---|---|---|
{rows}
"""
    (OUT / "MANIFEST.md").write_text(text, encoding="utf-8", newline="\n")
    return fingerprint


# ====================================================================== MODULES.md (API reference from the code)
def _seg(src: str, node) -> str:
    s = ast.get_source_segment(src, node) or ast.unparse(node)
    s = " ".join(s.split())
    return s if len(s) <= 140 else s[:137] + "…"


def _sig(src: str, fn) -> str:
    a = " ".join(ast.unparse(fn.args).split())
    ret = f" -> {_seg(src, fn.returns)}" if fn.returns is not None else ""
    pre = "async " if isinstance(fn, ast.AsyncFunctionDef) else ""
    return f"{pre}{fn.name}({a}){ret}"


def _doc1(node) -> str:
    d = ast.get_docstring(node) or ""
    para = d.strip().split("\n\n")[0]
    para = " ".join(para.split())
    return para if len(para) <= 300 else para[:297] + "…"


def _is_dataclass(cls) -> bool:
    return any((isinstance(d, ast.Name) and d.id == "dataclass") or
               (isinstance(d, ast.Call) and getattr(d.func, "id", "") == "dataclass") or
               (isinstance(d, ast.Attribute) and d.attr == "dataclass") for d in cls.decorator_list)


def _comment_after(lines: list[str], lineno: int) -> str:
    line = lines[lineno - 1]
    m = re.search(r"\s#\s*(.*)$", line)
    return m.group(1).strip() if m and "\"" not in line[m.start():] else ""


def module_section(path: Path) -> str:
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines()
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return f"### `{rel(path)}`\n\n(could not be parsed: {e})\n\n"
    out = [f"### `{rel(path)}` ({len(lines)} lines)\n"]
    d = _doc1(tree)
    if d:
        out.append(f"{d}\n")
    consts, funcs, classes = [], [], []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and re.fullmatch(r"[A-Z_][A-Z0-9_]*", t.id) and node.value is not None:
                    consts.append(f"`{t.id}` = `{_seg(src, node.value)}`")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(node)
        elif isinstance(node, ast.ClassDef):
            classes.append(node)
    if consts:
        out.append("**Constants:** " + " · ".join(consts) + "\n")
    for fn in funcs:
        doc = _doc1(fn)
        out.append(f"- `{_sig(src, fn)}`" + (f" – {doc}" if doc else ""))
    if funcs:
        out.append("")
    for cls in classes:
        bases = ", ".join(_seg(src, b) for b in cls.bases)
        out.append(f"**class `{cls.name}`**" + (f"(`{bases}`)" if bases else "") +
                   (f" – {_doc1(cls)}" if _doc1(cls) else ""))
        if _is_dataclass(cls):
            rows = []
            for n in cls.body:
                if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                    default = _seg(src, n.value) if n.value is not None else "(required)"
                    note = _comment_after(lines, n.lineno)
                    rows.append(f"| `{n.target.id}` | `{_seg(src, n.annotation)}` | `{default}` | {note} |")
            if rows:
                out.append("\n| Field | Type | Default | Note |\n|---|---|---|---|\n" + "\n".join(rows))
        meths = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        cvars = [f"`{t.id}`" for n in cls.body if isinstance(n, ast.Assign) for t in n.targets
                 if isinstance(t, ast.Name) and not _is_dataclass(cls)]
        if cvars:
            out.append("\n  Class attributes: " + ", ".join(cvars))
        for m in meths:
            doc = _doc1(m)
            out.append(f"  - `{_sig(src, m)}`" + (f" – {doc}" if doc else ""))
        out.append("")
    return "\n".join(out) + "\n"


def js_section(path: Path) -> str:
    src = path.read_text(encoding="utf-8")
    names = re.findall(r"^\s*(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)", src, re.M)
    out = [f"### `{rel(path)}` ({len(src.splitlines())} lines)\n"]
    if names:
        out.append("Functions: " + " · ".join(f"`{n}({a.strip()})`" for n, a in names))
    listeners = sorted(set(re.findall(r"ext\.([\w.]+)\.addListener", src)))
    if listeners:
        out.append("\nBrowser events handled: " + " · ".join(f"`{x}`" for x in listeners))
    return "\n".join(out) + "\n\n"


def write_modules(files: list[Path], fingerprint: str) -> None:
    py = [p for p in files if p.suffix == ".py" and not rel(p).startswith("desktop_app/tests/")]
    tests = [p for p in files if p.suffix == ".py" and rel(p).startswith("desktop_app/tests/test_")]
    js = [p for p in files if p.suffix == ".js" and "browser_extension/" in rel(p) + "/"
          and rel(p).startswith("desktop_app/browser_extension/")]
    groups = [("Entry point and scripts", [p for p in py if "/udp/" not in rel(p)]),
              ("Core (`udp/`)", [p for p in py if re.match(r"desktop_app/udp/[^/]+\.py$", rel(p))]),
              ("Download engines (`udp/engine/`)", [p for p in py if "/udp/engine/" in rel(p)]),
              ("User interface (`udp/gui/`)", [p for p in py if "/udp/gui/" in rel(p)])]
    total_lines = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in py)
    parts = [f"""# Module reference – Rangvo (formerly Universal Downloader Pro)

Project documents: [README](README.md) · [REBUILD](REBUILD.md) · [PHASES](PHASES.md) · [ARCHITECTURE](ARCHITECTURE.md) · **MODULES** · [DATABASE](DATABASE.md) · [API](API.md) · [SECURITY](SECURITY.md) · [ERROR-HANDLING](ERROR-HANDLING.md) · [PROMPTS](PROMPTS.md)

**Generated from the code by `scripts/make_rebuild_docs.py` – do not edit by hand** (edit the code's docstrings
instead and run the script again). Every module, its constants, functions (with their real signatures), classes,
methods and the fields of every dataclass – including all settings (`config.Settings`) and everything stored for a
download (`models.DownloadItem`). ARCHITECTURE.md explains how these pieces work together; this file is the exact
list. The code itself is in `rebuild/SOURCE-*.md` (set fingerprint `{fingerprint[:16]}…`, see rebuild/MANIFEST.md).

{len(py)} Python modules, {total_lines:,} lines (tests not counted).

## Contents
""" + "\n".join(f"- {g}: " + ", ".join(f"`{p.name}`" for p in ps) for g, ps in groups) + "\n"]
    for g, ps in groups:
        parts.append(f"\n## {g}\n")
        parts += [module_section(p) for p in ps]
    parts.append("\n## Browser extension (`browser_extension/`; the Firefox copy is generated from it)\n")
    parts += [js_section(p) for p in js]
    parts.append("\n## Tests (`tests/`)\n\n| File | Tests |\n|---|---|\n")
    for p in tests:
        names = re.findall(r"^def (test_\w+)", p.read_text(encoding="utf-8"), re.M)
        parts.append(f"| `{p.name}` | {len(names)}: " + ", ".join(f"`{n}`" for n in names) + " |\n")
    n_tests = sum(len(re.findall(r"^def test_", p.read_text(encoding="utf-8"), re.M)) for p in tests)
    parts.append(f"\n{n_tests} test functions in {len(tests)} files (parametrised tests count once here).\n")
    (APP / "MODULES.md").write_text("".join(parts), encoding="utf-8", newline="\n")


# ====================================================================== REBUILD.md §7
def sync_restore_script() -> None:
    """Keep the copy of restore_from_rebuild.py printed in REBUILD.md identical to the real file."""
    doc = APP / "REBUILD.md"
    if not doc.exists():
        return
    text = doc.read_text(encoding="utf-8")
    a, b = "<!-- RESTORE-SCRIPT-START -->", "<!-- RESTORE-SCRIPT-END -->"
    if a not in text or b not in text:
        return
    script = (APP / "scripts" / "restore_from_rebuild.py").read_text(encoding="utf-8")
    f = fence_for(script)
    block = f"{a}\n{f}python\n{script if script.endswith(chr(10)) else script + chr(10)}{f}\n{b}"
    new = text[:text.index(a)] + block + text[text.index(b) + len(b):]
    if new != text:
        doc.write_text(new, encoding="utf-8", newline="\n")


# ====================================================================== main
def main() -> int:
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("*.md"):
        old.unlink()
    files = collect()
    entries, text_blocks, bin_blocks = {}, [], []
    for p in files:
        r = rel(p)
        data = p.read_bytes()
        kind = "text" if is_text(data) else "binary"
        entries[r] = {"bytes": len(data), "sha256": sha(data), "kind": kind, "part": ""}
        group = next(g for g, test in GROUPS if test(r))
        if kind == "text":
            text_blocks.append((group, r, file_block(r, data)))
        else:
            bin_blocks.append((group, r, asset_block(r, data)))
    order = {g: i for i, (g, _t) in enumerate(GROUPS)}
    text_blocks.sort(key=lambda b: (order[b[0]], b[1]))
    src_names = write_parts("SOURCE", "source", pack(text_blocks, PART_LIMIT), entries)
    asset_names = write_parts("ASSETS", "binary assets", pack(bin_blocks, ASSET_LIMIT), entries)
    fingerprint = write_manifest(entries, src_names, asset_names)
    write_modules(files, fingerprint)
    sync_restore_script()
    print(f"rebuild set: {len(entries)} files, {len(src_names)} source part(s), {len(asset_names)} asset part(s)")
    print(f"set fingerprint: {fingerprint}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
