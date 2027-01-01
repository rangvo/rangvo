"""Phase 101 (the owner: "Run OCR automatically on scanned pages"): Word files joined into one, in order – used when
a PDF mixes typed and scanned pages: the typed runs are converted by pdf2docx, the scanned runs read by OCR, and the
parts joined here, each starting on a new page. Pictures come along (their parts copied and re-linked), so does
text, tables and lists. python-docx only (MIT)."""
from __future__ import annotations

import copy

from docx import Document
from docx.enum.text import WD_BREAK
from docx.opc.constants import RELATIONSHIP_TYPE as RT

_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_LINK_ATTRS = (_R + "embed", _R + "link", _R + "id")


def join(parts: list[str], out: str, sections: bool = False) -> str:
    """Join the .docx files `parts` into `out` (the first one's page size, margins and styles are kept).
    `sections` (Phase 133): every part keeps its own page size, margins and columns."""
    if not parts:
        raise ValueError("nothing to join")
    base = Document(parts[0])
    body = base.element.body
    for path in parts[1:]:
        extra = Document(path)
        if sections:
            _end_section(body, extra.element.body.sectPr)
        else:
            last = base.paragraphs[-1] if base.paragraphs else base.add_paragraph()
            last.add_run().add_break(WD_BREAK.PAGE)      # (each part starts on a new page, as in the PDF)
        rids: dict[str, str] = {}
        for rid, rel in extra.part.rels.items():
            if rel.is_external:
                if rel.reltype == RT.HYPERLINK:
                    rids[rid] = base.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                continue
            if rel.reltype == RT.IMAGE:
                img = base.part.package.get_or_add_image_part(_ImageStream(rel.target_part.blob))
                rids[rid] = base.part.relate_to(img, RT.IMAGE)
        sect, added = body.sectPr, []
        for el in list(extra.element.body):
            if el.tag.endswith("}sectPr"):
                continue                                 # (the first part's page setup is kept)
            el = copy.deepcopy(el)
            added.append(el)
            for node in el.iter():
                for attr in _LINK_ATTRS:
                    v = node.get(attr)
                    if v and v in rids:
                        node.set(attr, rids[v])
            if sect is not None:
                sect.addprevious(el)
            else:
                body.append(el)
        if sections:
            _on_a_new_page([*added, *([sect] if sect is not None else [])])
    if sections:                                         # (Word wants every floating thing numbered once)
        for n, el in enumerate((e for e in body.iter() if e.tag == _WP + "docPr"), 1):
            el.set("id", str(n))
    base.save(out)
    return out


_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"


def _end_section(body, following) -> None:
    """The document so far keeps its page setup in its last paragraph; the page setup of `following` rules from here on."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    own = body.sectPr
    last = own.getprevious() if own is not None else (body[-1] if len(body) else None)
    if last is None or last.tag != qn("w:p") or last.find(f"{qn('w:pPr')}/{qn('w:sectPr')}") is not None:
        last = OxmlElement("w:p")
        gap = OxmlElement("w:spacing")
        for k, v in (("before", "0"), ("after", "0"), ("line", "20"), ("lineRule", "exact")):
            gap.set(qn(f"w:{k}"), v)
        last.get_or_add_pPr().append(gap)
        own.addprevious(last) if own is not None else body.append(last)
    if own is not None:
        body.remove(own)
        last.get_or_add_pPr().append(own)
    if following is not None:
        new = copy.deepcopy(following)
        for ref in [e for e in new if e.tag in (qn("w:headerReference"), qn("w:footerReference"))]:
            new.remove(ref)
        body.append(new)


def _on_a_new_page(els) -> None:
    """The first page setup among `els` (a part may have several: columns) begins on a new page."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    sect = next((s for el in els for s in el.iter(qn("w:sectPr"))), None)
    if sect is not None:
        kind = sect.find(qn("w:type"))
        if kind is None:
            kind = OxmlElement("w:type")
            sect.insert(0, kind)
        kind.set(qn("w:val"), "nextPage")


class _ImageStream:
    """The picture's bytes, as the file-like object python-docx's image part wants."""

    def __init__(self, blob: bytes):
        import io
        self._b = io.BytesIO(blob)

    def read(self, *a):
        return self._b.read(*a)

    def seek(self, *a):
        return self._b.seek(*a)

    def tell(self):
        return self._b.tell()
