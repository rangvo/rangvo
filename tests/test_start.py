"""2.42.1: the app starts without an error (a real start, not --selftest), and no function imports a name the
module already imports while a function inside it uses that name – in 2.42.0 an "import time" inside main() made
`time` local to all of main(), so the start timer failed on every start and the status bar said "Something went
wrong"."""
import ast
import os
import pathlib
import socket
import subprocess
import sys
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _own(fn):
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        yield n
        stack.extend(c for c in ast.iter_child_nodes(n)
                     if not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)))


def _shadowed(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mod = {(a.asname or a.name).split(".")[0] for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
           for a in n.names}
    found = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        local = {}
        for n in _own(fn):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    name = (a.asname or a.name).split(".")[0]
                    if name in mod:
                        local.setdefault(name, n.lineno)
        declared = {x for n in _own(fn) if isinstance(n, (ast.Global, ast.Nonlocal)) for x in n.names}
        inner = [s for s in ast.walk(fn) if s is not fn and isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                            ast.Lambda))]
        for name, line in local.items():
            if name in declared:
                continue
            early = any(isinstance(n, ast.Name) and n.id == name and n.lineno < line for n in _own(fn))
            # (a function inside that uses it: only a problem when the import may not have run – it's
            # conditional, i.e. not at the top level of the function)
            top = any(isinstance(n, (ast.Import, ast.ImportFrom)) and n.lineno == line for n in fn.body)
            nested = not top and any(isinstance(n, ast.Name) and n.id == name for s in inner for n in ast.walk(s))
            if early or nested:
                found.append(f"{path.relative_to(ROOT)}:{line} {fn.name}() – '{name}'")
    return found


def test_no_function_hides_a_module_import():
    files = [ROOT / "main.py", *sorted((ROOT / "udp").rglob("*.py"))]
    bad = [x for f in files for x in _shadowed(f)]
    assert not bad, bad


def test_the_app_starts_without_an_error(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    run = tmp_path / "start.py"
    run.write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        sys.argv = [{str(ROOT / "main.py")!r}]
        from udp import config
        s = config.load()
        s.server_port, s.packs_asked, s.start_minimized = {port}, True, True
        config.save(s)
        from PySide6.QtWidgets import QApplication, QDialog
        QDialog.exec = lambda self: 0
        real = QApplication.exec
        def run(*_a):
            from PySide6.QtCore import QTimer
            QTimer.singleShot(2500, QApplication.quit)
            return real()
        QApplication.exec = run
        import main
        sys.exit(main.main())
    """), encoding="utf-8")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", UDP_DATA_DIR=str(tmp_path / "data"))
    p = subprocess.run([sys.executable, str(run)], cwd=str(ROOT), env=env, capture_output=True, text=True,
                       timeout=180)
    log = (tmp_path / "data" / "udp.log").read_text(encoding="utf-8", errors="replace")
    assert p.returncode == 0, p.stderr[-2000:]
    assert "Unexpected error" not in log, log[-3000:]
    assert "started in" in log
