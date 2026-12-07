"""Where the app keeps its data (settings, database, logs) and default download folder."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from . import APP_ID, APP_NAME, OLD_NAME


def data_dir() -> Path:
    """Per-user app-data folder. UDP_DATA_DIR overrides it (used by tests / portable mode)."""
    override = os.environ.get("UDP_DATA_DIR")
    if override:
        p = Path(override)
    elif sys.platform == "win32":
        p = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_ID
    else:
        p = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_ID
    p.mkdir(parents=True, exist_ok=True)
    return p


_TEST_DIR = re.compile(r"pytest-of-[^\\/]*[\\/]+pytest-\d+", re.I)


def is_test_leftover(path) -> bool:
    """Phase 61: a folder inside a test run's temporary folder (…/pytest-of-<user>/pytest-<n>/…). Before Phase 61 a
    test run could leave such a folder in the real settings (it is deleted by the next runs) – never a real choice."""
    return isinstance(path, str) and bool(_TEST_DIR.search(path))


def default_download_dir() -> Path:
    """Downloads\\Rangvo – or the folder of the old name (OLD_NAME, until Phase 77) on a PC that has it and not the
    new one (settings saved before keep their own folder anyway)."""
    new, old = Path.home() / "Downloads" / APP_NAME, Path.home() / "Downloads" / OLD_NAME
    return old if old.is_dir() and not new.exists() else new


def settings_file() -> Path:
    return data_dir() / "settings.json"


def db_file() -> Path:
    return data_dir() / "udp.db"


def log_file() -> Path:
    return data_dir() / "udp.log"
