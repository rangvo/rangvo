"""Phase 88: an explanation taken off a working page (its words are in Settings → Help & tips, udp/help_text.py).

moved_to_help() stands where the line was: a label that never shows, so the code around it (layouts, a later
setText) keeps working while the page stays clean."""
from __future__ import annotations

from PySide6.QtWidgets import QLabel


class _Moved(QLabel):
    def setVisible(self, _on: bool) -> None:          # (stays hidden, whatever the page asks)
        super().setVisible(False)


def moved_to_help() -> QLabel:
    lab = _Moved()
    lab.setObjectName("hint")
    lab.setVisible(False)
    return lab
