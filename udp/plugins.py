"""Private plug-ins folder (Phase 124.5, 14 Dec 2026).

A page that lives OUTSIDE the app can join the side menu on one PC without being part of Rangvo: if the folder
`private_plugins` exists next to `desktop_app` (or the folders named in the environment variable RANGVO_PLUGINS,
separated by ';'), every sub-folder in it that holds a `rangvo_plugin.py` adds one page under the heading
"PRIVATE". Nothing there = nothing changes. A plug-in that fails to load is skipped and written to the log; it can
never stop the app from starting.

A plug-in module defines:
    KEY   = "short_name"          (the page key becomes "plugin:short_name")
    LABEL = "Menu text"
    ICON  = "an icon name"        (optional)
    DESC  = "one line"            (optional)
    def make_page(window) -> QWidget

In a frozen (installed) build the folder next to the app is not looked at - only RANGVO_PLUGINS - so an installed
copy never runs code it did not ship with unless its owner asks for it. Under pytest it isn't looked at either (the
test suite must behave the same on every PC; a test names its folder in RANGVO_PLUGINS).
"""
from __future__ import annotations

import importlib.util
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

GROUP = "PRIVATE"
FILE = "rangvo_plugin.py"
ENV = "RANGVO_PLUGINS"


@dataclass
class Plugin:
    key: str
    label: str
    icon: str
    desc: str
    module: object
    folder: Path


def folders() -> list[Path]:
    out = [Path(p) for p in os.environ.get(ENV, "").split(";") if p.strip()]
    if not getattr(sys, "frozen", False) and "pytest" not in sys.modules:
        out.append(Path(__file__).resolve().parents[2] / "private_plugins")
    return [p for p in dict.fromkeys(out) if p.is_dir()]


def discover() -> list[Plugin]:
    found: list[Plugin] = []
    keys: set[str] = set()
    for base in folders():
        for sub in sorted(p for p in base.iterdir() if p.is_dir()):
            f = sub / FILE
            if not f.is_file():
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"rangvo_private_plugin_{sub.name}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                key = "plugin:" + str(mod.KEY)
                if key in keys or not callable(getattr(mod, "make_page", None)):
                    raise ValueError("KEY used twice or no make_page()")
                keys.add(key)
                found.append(Plugin(key, str(mod.LABEL), str(getattr(mod, "ICON", "puzzle-outline")),
                                    str(getattr(mod, "DESC", "")), mod, sub))
            except Exception:  # noqa: BLE001 – a broken plug-in never stops the app
                log.exception("private plug-in %s skipped", sub)
    return found


def extend_nav(nav: list, plugins: list[Plugin]) -> None:
    """Adds (or replaces) the PRIVATE heading at the end of the side-menu table."""
    nav[:] = [g for g in nav if g[0] != GROUP]
    if plugins:
        nav.append((GROUP, [(p.key, p.label, p.icon, p.desc) for p in plugins]))


def make_page(plugins: list[Plugin], key: str, window):
    p = next((p for p in plugins if p.key == key), None)
    return None if p is None else p.module.make_page(window)
