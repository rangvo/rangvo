"""Phase 96 – PDF → Word without an Enter at the end of every line (the owner, 25 Nov: *"while converting a pdf
file to word there are paragraph or enter in every lines, I have to manually replace those with space in word,
human don't use enter after writing every lines"*).

Why it happened: pdf2docx (MIT) puts a hard line break after a line when its text block is narrower than half the
page (indented quotes, columns, most court judgments) – **every** line of it – or when more than a tenth of the line
is left empty at its end (ordinary left-aligned text). In Word those breaks must be removed by hand.

The rule here is the one a word processor wraps by: **a line ended early on purpose only if the first word of the
next line would have fitted after it.** Running text flows again (Word wraps it in its own fonts); an address,
a poem, a list of names keep their line ends. pdf2docx still decides paragraphs, tables, pictures and styles.

Also: in PDFs that place every word by itself (justified legal text), pdf2docx joined the words without spaces
("Apartitionsuitseeks…") – a space goes back wherever two pieces of a line stand apart.

`install()` replaces `pdf2docx.text.Lines.Lines.parse_line_break` once (the original stays as `_original`)."""
from __future__ import annotations

_original = None


def _first_word_width(line) -> float:
    text = (line.text or "").strip()
    if not text:
        return 0.0
    word = text.split()[0]
    x0, _y0, x1, _y1 = line.bbox
    return abs(x1 - x0) * len(word) / max(1, len(text))


def _space_after(span) -> bool:
    """A space put at the end of a text span (False when it has no characters to copy from)."""
    from pdf2docx.text.Char import Char
    chars = getattr(span, "chars", None)
    if not chars:
        return False
    last = chars[-1]
    x1, y0, y1 = last.bbox[2], last.bbox[1], last.bbox[3]
    chars.append(Char({"c": " ", "bbox": (x1, y0, x1, y1), "origin": last.origin}))
    return True


def _add_space(line) -> None:
    for span in reversed(list(line.spans)):
        if _space_after(span):
            return


def _spaces_inside(line, horizontal: bool) -> None:
    """Words of one line that are separate spans standing apart (pdf2docx drops the blank spans between them)."""
    spans = [sp for sp in line.spans if getattr(sp, "chars", None)]
    for a, b in zip(spans, spans[1:]):
        if horizontal:
            gap, height = b.bbox[0] - a.bbox[2], abs(a.bbox[3] - a.bbox[1])
        else:
            gap, height = b.bbox[1] - a.bbox[3], abs(a.bbox[2] - a.bbox[0])
        if gap > 0.15 * height and not a.text.endswith(" ") and not b.text.startswith(" "):
            _space_after(a)


def parse_line_break(self, bbox, line_break_width_ratio: float, line_break_free_space_ratio: float):
    """Hard break a row only where the next row's first word would have fitted (see the module's text)."""
    from pdf2docx.common.share import TextAlignment
    block = self.parent
    horizontal = block.is_horizontal_text
    idx0, idx1 = (0, 2) if horizontal else (3, 1)
    rows = self.group_by_physical_rows()
    for row in rows:
        row.sort_in_line_order()
        for line in row:
            line.line_break = 0
            _spaces_inside(line, horizontal)
        # pieces of one row that stand apart (words placed one by one): a space between them
        pieces = list(row)
        for a, b in zip(pieces, pieces[1:]):
            gap = b.bbox[idx0] - a.bbox[idx1]
            height = abs(a.bbox[3] - a.bbox[1]) if horizontal else abs(a.bbox[2] - a.bbox[0])
            if gap > 0.15 * height and not (a.text or "").endswith(" ") and not (b.text or "").startswith(" "):
                _add_space(a)
    # the edge a line could have reached: the block's own edge – but a block of one or two lines (an address)
    # is only as wide as its longest line, so there the edge of the page / cell counts
    few = len(rows) < 3
    left_edge = min(block.bbox[idx0], bbox[idx0]) if few else block.bbox[idx0]
    right_edge = max(block.bbox[idx1], bbox[idx1]) if few else block.bbox[idx1]
    for i, row in enumerate(rows[:-1]):
        if block.alignment == TextAlignment.RIGHT:
            end_line = row[0]
            free = abs(left_edge - end_line.bbox[idx0])
        else:
            end_line = row[-1]
            free = abs(right_edge - end_line.bbox[idx1])
        if block.alignment == TextAlignment.CENTER:
            free *= 2
        nxt = rows[i + 1]
        first = nxt[0]
        height = abs(first.bbox[3] - first.bbox[1]) if horizontal else abs(first.bbox[2] - first.bbox[0])
        if free > 1.3 * _first_word_width(first) + 0.5 * height:      # (a clear margin: widths are estimated)
            end_line.line_break = 1                              # (the writer ended this line here)
    for line in rows[-1] if rows else []:
        line.line_break = 0


def install() -> None:
    global _original
    from pdf2docx.text.Lines import Lines
    if _original is None:
        _original = Lines.parse_line_break
        Lines.parse_line_break = parse_line_break


def uninstall() -> None:
    global _original
    from pdf2docx.text.Lines import Lines
    if _original is not None:
        Lines.parse_line_break = _original
        _original = None
