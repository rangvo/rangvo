"""Phase 140 – big pages are made in small steps, so the window goes on answering.

freezes.log of 26 Dec 2026: the window stood still for 1.0–1.4 s soon after each start, because the Video Editor was made
in one go. A page that is a `Stepwise` widget makes itself in `_make()`, a generator: each `yield` is a place where the
window may answer in between. `Page(...)` makes all of it at once, as ever; `Page(..., in_steps=True)` only the first
piece – `make_more()` the next ones (idle_work.IdleBuilder calls it between two moments of nothing happening).
"""
from __future__ import annotations

from . import theme


class Stepwise:
    """For a widget: `class Page(QWidget, Stepwise)`. Until `made` is True only its maker may touch it."""
    made = False
    _steps = None

    def start_making(self, steps, in_steps: bool = False) -> None:
        self._steps = steps
        if in_steps:
            self.make_more()
        else:
            self.finish_making()

    def make_more(self) -> bool:
        """The next piece. True while there may be more."""
        if self.made:
            return False
        with theme.building():
            try:
                next(self._steps)
                return True
            except StopIteration:
                self.made, self._steps = True, None
        return False

    def finish_making(self) -> None:
        with theme.building():                     # (once for all the pieces)
            while self.make_more():
                pass
