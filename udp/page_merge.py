"""Merge pages: several scans joined into one page (Phase 70 – replaces Phase 68's "ID card" button).

The common case is a card: cut the front and the back (Scan & enhance → Cut to the paper), select both pages and
press Merge – one page with both sides, a gap between them. It works for any number of pages and any scans (two
receipts, the pages of a passport, a photo and its back).

* **Arrangement**: one under the other, or side by side; each one centred across the other direction.
* **Gap**: in millimetres (5 mm by default), white.
* **Background**: none – the page is just the scans and the gaps (with a small white margin) – or a sheet of paper
  (A4, Letter, Legal), the scans centred on it. The sheet is turned to landscape when the scans side by side fit
  only that way.
* **Real size**: each scan keeps its size from its own resolution (a card scanned at 300 dpi is 85.6 × 54 mm), and the
  page gets the finest resolution among them. A picture without a known resolution (a phone photo) counts as 300 dpi.
  Only when the scans don't fit on the chosen sheet are they made smaller, all by the same amount.

OpenCV / NumPy only; the result is a picture (BGR) and its resolution – Scan & enhance makes it a page of its own.
"""
from __future__ import annotations

import cv2
import numpy as np

PAPERS = {"a4": (210.0, 297.0), "letter": (215.9, 279.4), "legal": (215.9, 355.6), "foolscap": (215.9, 342.9)}
PAPER_NAMES = {"": "None – just the scans", "a4": "A4", "letter": "Letter", "legal": "Legal",
               "foolscap": "Foolscap (FS, 8.5 × 13.5 in)"}
UNKNOWN_DPI = 300
MARGIN_MM = 4.0                    # around the scans when there is no sheet
SHEET_MARGIN_MM = 10.0             # the least room at a sheet's edges


def merge(images: list, dpis: list, side_by_side: bool = False, gap_mm: float = 5.0, paper: str = "",
          max_dpi: int = 600) -> tuple[np.ndarray, int]:
    """Join the pictures (BGR) into one. Returns (picture, its dpi)."""
    if len(images) < 1:
        raise ValueError("no pages to merge")
    dpis = [int(d) if d and int(d) >= 50 else UNKNOWN_DPI for d in dpis]
    out_dpi = max(150, min(max_dpi, max(dpis)))
    parts = []
    for img, d in zip(images, dpis):
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        k = out_dpi / d
        if abs(k - 1) > 1e-3:
            img = cv2.resize(img, (max(1, round(img.shape[1] * k)), max(1, round(img.shape[0] * k))),
                             interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        parts.append(img)
    px = lambda mm: max(0, int(round(mm / 25.4 * out_dpi)))          # noqa: E731
    gap = px(gap_mm)
    if side_by_side:
        cw = sum(p.shape[1] for p in parts) + gap * (len(parts) - 1)
        ch = max(p.shape[0] for p in parts)
    else:
        cw = max(p.shape[1] for p in parts)
        ch = sum(p.shape[0] for p in parts) + gap * (len(parts) - 1)
    if paper in PAPERS:
        pw, ph = (px(v) for v in PAPERS[paper])
        if cw > ch and (cw > pw - 2 * px(SHEET_MARGIN_MM)) and pw < ph:
            pw, ph = ph, pw                                 # (side by side, too wide: the sheet turned)
        room_w, room_h = pw - 2 * px(SHEET_MARGIN_MM), ph - 2 * px(SHEET_MARGIN_MM)
        k = min(1.0, room_w / max(1, cw), room_h / max(1, ch))
    else:
        m = px(MARGIN_MM)
        pw, ph, k = cw + 2 * m, ch + 2 * m, 1.0
    if k < 1.0:                                             # too big for the sheet: all made smaller alike
        parts = [cv2.resize(p, (max(1, int(p.shape[1] * k)), max(1, int(p.shape[0] * k))),
                            interpolation=cv2.INTER_AREA) for p in parts]
        gap = int(gap * k)
        cw = int(cw * k)
        ch = int(ch * k)
        if side_by_side:
            cw = sum(p.shape[1] for p in parts) + gap * (len(parts) - 1)
        else:
            ch = sum(p.shape[0] for p in parts) + gap * (len(parts) - 1)
    page = np.full((ph, pw, 3), 255, np.uint8)
    x, y = (pw - cw) // 2, (ph - ch) // 2
    for p in parts:
        h, w = p.shape[:2]
        if side_by_side:
            page[y + (ch - h) // 2:y + (ch - h) // 2 + h, x:x + w] = p
            x += w + gap
        else:
            page[y:y + h, x + (cw - w) // 2:x + (cw - w) // 2 + w] = p
            y += h + gap
    return page, out_dpi
