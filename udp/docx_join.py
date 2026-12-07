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


def join(parts: list[str], out: str) -> str:
    """Join the .docx files `parts` into `out` (the first one's page size, margins and styles are kept)."""
    if not parts:
        raise ValueError("nothing to join")
    base = Document(parts[0])
    body = base.element.body
    for path in parts[1:]:
        extra = Document(path)
        last = base.paragraphs[-1] if base.paragraphs else base.add_paragraph()
        last.add_run().add_break(WD_BREAK.PAGE)          # (each part starts on a new page, as in the PDF)
        rids: dict[str, str] = {}
        for rid, rel in extra.part.rels.items():
            if rel.is_external:
                if rel.reltype == RT.HYPERLINK:
                    rids[rid] = base.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                continue
            if rel.reltype == RT.IMAGE:
                img = base.part.package.get_or_add_image_part(_ImageStream(rel.target_part.blob))
                rids[rid] = base.part.relate_to(img, RT.IMAGE)
        sect = body.sectPr
        for el in list(extra.element.body):
            if el.tag.endswith("}sectPr"):
                continue                                 # (the first part's page setup is kept)
            el = copy.deepcopy(el)
            for node in el.iter():
                for attr in _LINK_ATTRS:
                    v = node.get(attr)
                    if v and v in rids:
                        node.set(attr, rids[v])
            if sect is not None:
                sect.addprevious(el)
            else:
                body.append(el)
    base.save(out)
    return out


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
