"""31 Dec 2026: a page of the menu that isn't part of every copy. A copy that has the page's files shows it in its place; one that hasn't
is whole without it – menu, keys (Ctrl+1 … in the menu's order, no gap), packs, Find anything and tips are made from what is there."""
from __future__ import annotations


def tab():
    """The module that describes the page, or None."""
    try:
        from . import extra_page
    except ImportError:
        return None
    return extra_page
