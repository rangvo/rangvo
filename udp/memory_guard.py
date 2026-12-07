"""Phase 92 – big files without a crash: work that would need more memory than this PC has free is refused with a
plain message (what it needs, what is free, what helps) instead of the app running out of memory and closing.

Used before a picture is decoded in full (Images, combining pictures into a PDF) and before a video is imported
and exported in the Editor. The estimate is deliberately generous; when the free memory can't be read (no
psutil), nothing is refused.
"""
from __future__ import annotations

MAX_PIXELS = 600_000_000          # a 600-megapixel picture (a huge panorama) – beyond that the app says no


class NotEnoughMemory(RuntimeError):
    pass


def free_mb() -> int | None:
    try:
        import psutil
        return int(psutil.virtual_memory().available // (1024 * 1024))
    except Exception:  # noqa: BLE001
        return None


def total_mb() -> int | None:
    try:
        import psutil
        return int(psutil.virtual_memory().total // (1024 * 1024))
    except Exception:  # noqa: BLE001
        return None


def picture_need_mb(width: int, height: int, copies: float = 3.0) -> int:
    """About how much memory working on a picture takes (4 bytes a pixel, a few copies while it is edited)."""
    return int(width * height * 4 * copies / (1024 * 1024)) + 50


def _size(mb: int) -> str:
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb} MB"


def check(need_mb: int, what: str, hint: str = "close other programs and try again") -> None:
    """Raise NotEnoughMemory when `need_mb` is clearly more than is free (keeping 300 MB for Windows and the app)."""
    free = free_mb()
    if free is None:
        return
    if need_mb > free - 300:
        raise NotEnoughMemory(f"{what} needs about {_size(need_mb)} of memory, and only {_size(max(0, free))} is "
                              f"free on this PC right now – {hint}.")


def check_picture(width: int, height: int, what: str = "This picture") -> None:
    mp = width * height / 1e6
    if width * height > MAX_PIXELS:
        raise NotEnoughMemory(f"{what} is {mp:,.0f} megapixels – more than the app works on "
                              f"({MAX_PIXELS / 1e6:,.0f}). Make it smaller in another program first.")
    check(picture_need_mb(width, height), f"{what} ({mp:,.0f} megapixels)",
          "close other programs, or make it smaller first")
