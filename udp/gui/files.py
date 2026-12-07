"""Open / Show in folder buttons: they say so when the file was moved or deleted, instead of doing nothing
(or opening a folder that no longer holds it)."""
from __future__ import annotations

import os

from PySide6.QtWidgets import QMessageBox

from .. import system


def _missing(parent, path: str) -> None:
    name = os.path.basename(path.rstrip("\\/")) or path or "The file"
    QMessageBox.information(parent, "File not found",
                            f"“{name}” is no longer there – it was moved, renamed or deleted.\n\n{path}")


def open_file(parent, path: str) -> bool:
    if system.open_path(path):
        return True
    _missing(parent, path)
    return False


def show_in_folder(parent, path: str) -> bool:
    if system.reveal_in_folder(path):
        return True
    _missing(parent, path)
    return False
