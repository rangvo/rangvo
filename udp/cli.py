"""Command line for Rangvo (Phase 24, point 3.6) – `udp.bat …` (see API.md).

    udp add <link> [<link>…] [--folder DIR] [--name FILE] [--queue NAME] [--later] [--ask]
    udp list [--status downloading|queued|paused|completed|failed] [--json]
    udp status <id>          udp pause <id|all>          udp resume <id|all>
    udp remove <id> [--delete-file]
    udp queues               udp queue start|stop [NAME]          udp show

It talks to the running app over the private channel (udp/ipc.py – only programs of the same Windows user, no
token needed). `add` starts the app when it isn't running; the other commands need it running.
Exit codes: 0 done, 1 refused / not found, 2 the app isn't running.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def _attach_console() -> None:
    """The .exe is a window program: borrow the console of the command prompt that started it."""
    if sys.platform != "win32" or sys.stdout is not None:
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):        # ATTACH_PARENT_PROCESS
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            sys.stderr = sys.stdout
    except Exception:  # noqa: BLE001
        pass
    if sys.stdout is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")


def _size(n) -> str:
    if not n:
        return "–"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return "–"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="udp", description="Rangvo from the command line.")
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("add", help="add downloads")
    a.add_argument("links", nargs="+")
    a.add_argument("--folder", help="save into this folder (full path)")
    a.add_argument("--name", help="file name (one link only)")
    a.add_argument("--queue", help="put into this named queue")
    a.add_argument("--later", action="store_true", help="only queue them, don't start now")
    a.add_argument("--ask", action="store_true", help="show the app's Add dialog instead")
    ls = sub.add_parser("list", help="list the downloads")
    ls.add_argument("--status", choices=["downloading", "queued", "paused", "processing", "completed", "failed"])
    ls.add_argument("--json", action="store_true")
    st = sub.add_parser("status", help="one download")
    st.add_argument("id")
    st.add_argument("--json", action="store_true")
    for name in ("pause", "resume"):
        x = sub.add_parser(name, help=f"{name} a download (or 'all')")
        x.add_argument("id")
    rm = sub.add_parser("remove", help="remove a download from the list")
    rm.add_argument("id")
    rm.add_argument("--delete-file", action="store_true", help="also delete the downloaded file")
    sub.add_parser("queues", help="list the queues")
    q = sub.add_parser("queue", help="start or stop a queue")
    q.add_argument("action", choices=["start", "stop"])
    q.add_argument("name", nargs="?", default="", help="a named queue (default: the main queue)")
    sub.add_parser("show", help="bring the app's window to the front")
    return p


def _request(msg: dict, start_app: bool = False, wait: float = 40.0) -> dict | None:
    from . import APP_ID, ipc
    msg = {**msg, "_trusted": True}
    pong = ipc.request({"cmd": "ping"}, timeout=3)
    if not (pong and pong.get("app") == APP_ID):
        if not start_app or not _start_app():
            return None
        end = time.monotonic() + wait
        while time.monotonic() < end:
            time.sleep(0.5)
            pong = ipc.request({"cmd": "ping"}, timeout=2)
            if pong and pong.get("app") == APP_ID:
                break
        else:
            return None
    return ipc.request(msg, timeout=20)


def _start_app() -> bool:
    from . import native_host
    if native_host._launch_app():
        return True
    import subprocess
    try:                                            # (the app never ran yet: no host.json – start it directly)
        subprocess.Popen(native_host._app_command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=0x00000008 | 0x00000200 if sys.platform == "win32" else 0)
        return True
    except OSError:
        return False


def main(argv: list[str]) -> int:
    _attach_console()
    args = _parser().parse_args(argv)
    out = sys.stdout
    c = args.command
    if c == "add":
        if args.name and len(args.links) > 1:
            print("--name works with one link only", file=sys.stderr)
            return 1
        folder = os.path.abspath(args.folder) if args.folder else ""
        msg = {"cmd": "add", "urls": args.links, "ask": args.ask, "filename": args.name or "",
               "folder": folder, "queue": args.queue or ""}
        if args.later:
            msg["start"] = False
        reply = _request(msg, start_app=True)
    elif c == "list":
        reply = _request({"cmd": "list", "status_filter": args.status or ""})
    elif c == "status":
        reply = _request({"cmd": "status", "id": args.id})
    elif c in ("pause", "resume"):
        reply = _request({"cmd": c, "id": args.id})
    elif c == "remove":
        reply = _request({"cmd": "remove", "id": args.id, "delete_file": args.delete_file})
    elif c == "queues":
        reply = _request({"cmd": "queues"})
    elif c == "queue":
        reply = _request({"cmd": "queue", "action": args.action, "name": args.name})
    else:
        reply = _request({"cmd": "show"})
    if reply is None:
        print("Rangvo isn't running" + (" and couldn't be started." if c == "add" else
                                                           " – start it first."), file=sys.stderr)
        return 2
    if reply.get("error"):
        print(f"Error: {reply['error']}", file=sys.stderr)
        return 1
    if c == "list":
        if args.json:
            json.dump(reply["downloads"], out, indent=2)
            out.write("\n")
        else:
            for d in reply["downloads"]:
                name = d["filename"] or d["url"]
                prog = f"{d['progress']:5.1f}%" if d["status"] != "completed" else "  done"
                out.write(f"{d['id'][:8]}  {d['status']:<11} {prog}  {_size(d['size']):>9}  "
                          f"[{d['queue']}]  {name[:70]}\n")
            if not reply["downloads"]:
                out.write("No downloads.\n")
    elif c == "status":
        if args.json:
            json.dump(reply["download"], out, indent=2)
            out.write("\n")
        else:
            for k, v in reply["download"].items():
                out.write(f"{k:>11}: {v}\n")
    elif c == "queues":
        for q in reply["queues"]:
            out.write(f"{q['name']:<20} {'running' if q['running'] else 'stopped':<8} "
                      f"{q['max_parallel']} at once\n")
    elif c == "add":
        ids = reply.get("ids")
        out.write(f"Added {reply.get('count', 0)} download(s)" + (": " + " ".join(i[:8] for i in ids) if ids else
                                                                  " (see the app)") + "\n")
    out.flush()
    return 0
