"""DOCX extraction with python-docx, preserving body order (paragraphs + tables)."""

from __future__ import annotations

import io
import re
import time
from typing import Optional

from ..models import (
    Document,
    DocumentElement,
    DocumentMetadata,
    ElementType,
    ExtractionMethod,
    Table,
)
from ..utils import normalize_text, table_to_text
from .base import BaseExtractor, make_page, text_element

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_HEADING_STYLE_RE = re.compile(r"^heading\s*(\d)$", re.I)


class DOCXExtractor(BaseExtractor):
    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        import docx
        from docx.table import Table as DocxTable
        from docx.text.paragraph import Paragraph

        t0 = time.perf_counter()
        d = docx.Document(io.BytesIO(data))
        self._fill_metadata(d, metadata)
        self._num_formats = self._numbering_formats(d)

        elements: list[DocumentElement] = []
        for block in d.iter_inner_content():
            if isinstance(block, Paragraph):
                el = self._paragraph(block)
            elif isinstance(block, DocxTable):
                el = self._table(block)
            else:
                el = None
            if el:
                elements.append(el)

        page = make_page(
            1, elements, ExtractionMethod.NATIVE, 1.0, methods_tried=[ExtractionMethod.NATIVE]
        )
        image_count = len(d.inline_shapes)
        doc = self.build_document(metadata, [page])
        if image_count:
            doc.metadata.extra["inline_images"] = image_count
            doc.warnings.append(f"{image_count} embedded image(s) were not OCR'd")
        doc.stats.pages_native = 1
        doc.stats.duration_seconds = round(time.perf_counter() - t0, 3)
        return doc

    # ---------------------------------------------------------------- paragraphs
    def _paragraph(self, p) -> Optional[DocumentElement]:
        plain = normalize_text(p.text)
        if not plain:
            return None
        style = (p.style.name if p.style is not None else "") or ""
        sl = style.lower()
        common = dict(
            page_number=1, method=ExtractionMethod.NATIVE, confidence=1.0, metadata={"style": style}
        )

        if sl == "title":
            return text_element(ElementType.TITLE, plain, level=1, **common)
        if sl == "subtitle":
            return text_element(ElementType.HEADING, plain, level=2, **common)
        m = _HEADING_STYLE_RE.match(sl)
        if m:
            lvl = min(int(m.group(1)), 6)
            return text_element(ElementType.HEADING, plain, level=lvl, **common)

        inline = self._inline_markdown(p) or plain

        num = self._list_info(p)
        if num is not None or sl.startswith("list"):
            ilvl, ordered = num if num is not None else (0, "number" in sl)
            marker = "1." if ordered else "-"
            common["metadata"]["ordered"] = ordered
            return text_element(
                ElementType.LIST_ITEM,
                plain,
                markdown=f"{'  ' * ilvl}{marker} {inline}",
                level=ilvl,
                **common,
            )
        if "quote" in sl:
            return text_element(ElementType.QUOTE, plain, **common)
        if "code" in sl or "preformatted" in sl or "macro" in sl:
            return text_element(ElementType.CODE, p.text, **common)
        if sl == "caption":
            return text_element(ElementType.PARAGRAPH, plain, markdown=f"*{plain}*", **common)
        return text_element(ElementType.PARAGRAPH, plain, markdown=inline, **common)

    def _inline_markdown(self, p) -> str:
        from docx.text.hyperlink import Hyperlink

        parts: list[str] = []
        for item in p.iter_inner_content():
            if isinstance(item, Hyperlink):
                txt = item.text
                url = getattr(item, "url", "") or ""
                parts.append(f"[{txt}]({url})" if url and self.config.html_keep_links else txt)
                continue
            txt = item.text
            if not txt:
                continue
            lead = txt[: len(txt) - len(txt.lstrip())]
            trail = txt[len(txt.rstrip()) :]
            core = txt.strip()
            if core:
                if item.bold and item.italic:
                    core = f"***{core}***"
                elif item.bold:
                    core = f"**{core}**"
                elif item.italic:
                    core = f"*{core}*"
            parts.append(lead + core + trail)
        md = "".join(parts)
        md = re.sub(r"\*\*\*\*", "", md)  # merge adjacent bold runs
        return normalize_text(md)

    def _list_info(self, p) -> Optional[tuple[int, bool]]:
        ppr = p._p.pPr
        if ppr is None or ppr.numPr is None:
            # numbering may be inherited from the paragraph style
            style = p.style
            while style is not None:
                sppr = style.element.pPr
                if sppr is not None and sppr.numPr is not None and sppr.numPr.numId is not None:
                    num_id = sppr.numPr.numId.val
                    ilvl = sppr.numPr.ilvl.val if sppr.numPr.ilvl is not None else 0
                    return ilvl, self._is_ordered(num_id, ilvl)
                style = style.base_style
            return None
        numpr = ppr.numPr
        if numpr.numId is None or numpr.numId.val == 0:
            return None
        ilvl = numpr.ilvl.val if numpr.ilvl is not None else 0
        return ilvl, self._is_ordered(numpr.numId.val, ilvl)

    def _is_ordered(self, num_id: int, ilvl: int) -> bool:
        fmt = self._num_formats.get((num_id, ilvl))
        return bool(fmt) and fmt not in ("bullet", "none")

    @staticmethod
    def _numbering_formats(d) -> dict[tuple[int, int], str]:
        """Map (numId, ilvl) -> numFmt ('bullet', 'decimal', ...)."""
        try:
            numbering = d.part.numbering_part.element
        except Exception:  # noqa: BLE001
            return {}
        abstract: dict[str, dict[int, str]] = {}
        for an in numbering.findall(f"{_W}abstractNum"):
            aid = an.get(f"{_W}abstractNumId")
            levels = {}
            for lvl in an.findall(f"{_W}lvl"):
                fmt = lvl.find(f"{_W}numFmt")
                levels[int(lvl.get(f"{_W}ilvl", 0))] = (
                    fmt.get(f"{_W}val") if fmt is not None else "bullet"
                )
            abstract[aid] = levels
        out: dict[tuple[int, int], str] = {}
        for num in numbering.findall(f"{_W}num"):
            nid = int(num.get(f"{_W}numId"))
            ref = num.find(f"{_W}abstractNumId")
            if ref is None:
                continue
            for ilvl, fmt in abstract.get(ref.get(f"{_W}val"), {}).items():
                out[(nid, ilvl)] = fmt
        return out

    # -------------------------------------------------------------------- tables
    def _table(self, t) -> Optional[DocumentElement]:
        rows: list[list[str]] = []
        for row in t.rows:
            cells, prev = [], None
            for cell in row.cells:
                # merged cells are returned repeatedly; keep text once
                txt = (
                    ""
                    if prev is not None and cell._tc is prev
                    else normalize_text(cell.text).replace("\n", " ")
                )
                cells.append(txt)
                prev = cell._tc
            if any(cells):
                rows.append(cells)
        if not rows:
            return None
        if len(rows) == 1 or max(len(r) for r in rows) == 1:
            text = normalize_text("\n".join(" ".join(r) for r in rows))
            return text_element(ElementType.PARAGRAPH, text, page_number=1)
        tbl = Table(header=rows[0], rows=rows[1:], page_number=1)
        return DocumentElement(
            type=ElementType.TABLE,
            text=table_to_text(tbl.header, tbl.rows),
            markdown=tbl.markdown,
            table=tbl,
            page_number=1,
        )

    # ------------------------------------------------------------------ metadata
    @staticmethod
    def _fill_metadata(d, md: DocumentMetadata) -> None:
        cp = d.core_properties
        md.mime_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        md.title = md.title or cp.title or None
        md.author = md.author or cp.author or None
        md.subject = cp.subject or None
        md.keywords = [k.strip() for k in re.split(r"[;,]", cp.keywords or "") if k.strip()]
        md.language = cp.language or None
        md.created_at = cp.created
        md.modified_at = cp.modified
        md.page_count = 1
        extra = {
            "last_modified_by": cp.last_modified_by,
            "revision": cp.revision,
            "category": cp.category,
        }
        md.extra.update({k: v for k, v in extra.items() if v})
